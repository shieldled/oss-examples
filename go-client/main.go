// Command go-client is a ShieldNet client: it finds a device, streams a moving
// rainbow to it, and puts it back on exit.
package main

import (
	"context"
	"encoding/hex"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/shieldled/goshieldnet/discovery"
	"github.com/shieldled/goshieldnet/sled"
	"github.com/shieldled/goshieldnet/sledclient"
	v1 "github.com/shieldled/goshieldnet/v1"
)

const defaultPort = 7700 // the reference board's ShieldNet port

// The most pixel bytes a sledclient.Client sends in one frame, whatever the device takes.
const clientMaxFrame = v1.MaxMsgPayloadDefault - 16 - sled.PixelFrameHeader

type options struct {
	pskFile, instance, address string
	discover, sameHost         bool
	port, brightness           int
	fps, seconds               float64
}

func parseFlags() options {
	var o options
	flag.StringVar(&o.pskFile, "psk-file", "", "file holding the PSK, 64 hex digits (required)")
	flag.BoolVar(&o.discover, "discover", false, "list the devices found and exit")
	flag.StringVar(&o.instance, "instance", "", "the device's instance name (a UUID)")
	flag.StringVar(&o.address, "address", "", "connect to this address instead of discovering")
	flag.IntVar(&o.port, "port", defaultPort, "the device's port")
	flag.BoolVar(&o.sameHost, "same-host", false, "the device runs on this machine (an emulator)")
	flag.Float64Var(&o.fps, "fps", 30, "frames per second")
	flag.IntVar(&o.brightness, "brightness", 128, "0 to 255")
	flag.Float64Var(&o.seconds, "seconds", 0, "stop after this long (default: Ctrl-C)")
	flag.Parse()
	if o.pskFile == "" {
		log.Fatal("--psk-file is required")
	}
	if o.brightness < 0 || o.brightness > 255 {
		log.Fatal("--brightness must be 0 to 255")
	}
	return o
}

// --8<-- [start:discover]
// target is the device to drive.
type target struct {
	addr     string // host:port
	deviceID [8]byte
}

// discover browses mDNS for 3 seconds.
func discover() ([]discovery.Found, error) {
	return discovery.DiscoverAll(3 * time.Second)
}

func findDevice(o options) (target, error) {
	if o.address != "" {
		if o.instance == "" {
			return target{}, errors.New("--address needs --instance: the device ID comes from it")
		}
		id, err := sledclient.DeviceIDFromInstance(o.instance)
		if err != nil {
			return target{}, err
		}
		return target{fmt.Sprintf("%s:%d", o.address, o.port), id}, nil
	}
	all, err := discover()
	if err != nil {
		return target{}, err
	}
	var found []discovery.Found
	for _, f := range all {
		if o.instance == "" || strings.EqualFold(f.Instance, o.instance) {
			found = append(found, f)
		}
	}
	if len(found) != 1 {
		for _, f := range found {
			fmt.Printf("  %s  %s  %s\n", label(f), f.Addr(), printable(f.Instance))
		}
		return target{}, fmt.Errorf("%d devices found; pick one with --instance, "+
			"or use --address and --instance", len(found))
	}
	f := found[0]
	if !f.HasDeviceID {
		return target{}, fmt.Errorf("%s is not a UUID: no device ID", printable(f.Instance))
	}
	fmt.Printf("found %s at %s\n", label(f), f.Addr())
	return target{f.Addr(), f.DeviceID}, nil
}

func label(f discovery.Found) string {
	if l := f.TXT["label"]; l != "" {
		return printable(l)
	}
	return "?"
}

// printable replaces anything but printable ASCII with '?': names come unauthenticated
// from the network.
func printable(s string) string {
	return strings.Map(func(r rune) rune {
		if r >= 0x20 && r <= 0x7e {
			return r
		}
		return '?'
	}, s)
}

// --8<-- [end:discover]

// --8<-- [start:psk]
// loadPSK reads a 32-byte key written as 64 hex digits (spaces and line breaks
// allowed). The caller wipes the result with clear(); it is never printed.
func loadPSK(path string) ([]byte, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	if st, err := f.Stat(); err == nil && st.Mode().Perm()&0o077 != 0 {
		fmt.Fprintf(os.Stderr, "warning: other users can read %s; chmod 600 it\n", path)
	}
	raw := make([]byte, 256)
	defer clear(raw)
	n, err := io.ReadFull(f, raw)
	if err != nil && err != io.ErrUnexpectedEOF && err != io.EOF {
		return nil, err
	}
	digits := make([]byte, 0, len(raw))
	defer func() { clear(digits[:cap(digits)]) }()
	for _, c := range raw[:n] {
		if c != ' ' && c != '\t' && c != '\r' && c != '\n' {
			digits = append(digits, c)
		}
	}
	psk := make([]byte, 32)
	if len(digits) != 64 {
		return nil, fmt.Errorf("%s: expected 64 hex digits", path)
	}
	if _, err := hex.Decode(psk, digits); err != nil {
		clear(psk)
		return nil, fmt.Errorf("%s: expected 64 hex digits", path)
	}
	return psk, nil
}

// --8<-- [end:psk]

// --8<-- [start:connect]
// connect reads the key, admits a session and wipes the key again. The first
// call of a session reads DEVICE_INFO, so Geometry works once it returns.
func connect(t target, pskFile string, sameHost bool) (*sledclient.Client, error) {
	psk, err := loadPSK(pskFile)
	if err != nil {
		return nil, err
	}
	c, err := sledclient.Dial(t.addr, psk, t.deviceID, sledclient.Options{AllowSameHost: sameHost})
	clear(psk) // Dial has derived the keys it needs
	if err != nil {
		return nil, err
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := c.Admit(ctx); err != nil {
		c.Close()
		return nil, err
	}
	return c, nil
}

// --8<-- [end:connect]

// --8<-- [start:info]
// readInfo checks that the device takes pixel frames and that a whole frame
// fits in one.
func readInfo(c *sledclient.Client) (sled.Geometry, error) {
	g, _ := c.Geometry() // recorded at admission: no round trip
	fields, _ := c.Advertised()
	if !sled.HasCapability(fields, "pixel") {
		return g, errors.New("the device does not take pixel frames")
	}
	frameLen, err := sled.FrameBytes(g.Strips, g.LEDs) // always 4 bytes per LED: R, G, B, W
	if err != nil {
		return g, err
	}
	maxLen, err := sled.FrameLimit(g)
	if err != nil {
		return g, err
	}
	maxLen = min(maxLen, clientMaxFrame)
	kind := "RGB"
	if g.BPP == 4 {
		kind = "RGBW"
	}
	fmt.Printf("%d outputs x %d LEDs, %s, frames up to %d bytes\n", g.Strips, g.LEDs, kind, maxLen)
	if frameLen > maxLen {
		return g, fmt.Errorf("a whole frame is %d bytes; the device takes at most %d", frameLen, maxLen)
	}
	return g, nil
}

// --8<-- [end:info]

// --8<-- [start:animation]
// rainbow is a colour wheel along each output, turning once every period.
type rainbow struct {
	outputs, leds int
	period        time.Duration
	wheel, buf    []byte
}

func newRainbow(outputs, leds int) *rainbow {
	r := &rainbow{outputs: outputs, leds: leds, period: 4 * time.Second}
	for i := 0; i < leds; i++ {
		seg, x := i*768/leds/256, byte(i*768/leds%256)
		rgb := [3][3]byte{{255 - x, x, 0}, {0, 255 - x, x}, {x, 0, 255 - x}}[seg]
		r.wheel = append(r.wheel, rgb[0], rgb[1], rgb[2], 0) // W stays 0: colour only
	}
	r.buf = make([]byte, outputs*leds*4)
	return r
}

// frame returns the frame for t after the start.
func (r *rainbow) frame(t time.Duration) []byte {
	shift := int(int64(t)*int64(r.leds)/int64(r.period)) % r.leds * 4
	for o := 0; o < r.outputs; o++ {
		one := r.buf[o*r.leds*4 : (o+1)*r.leds*4]
		n := copy(one, r.wheel[shift:])
		copy(one[n:], r.wheel[:shift])
	}
	return r.buf
}

func (r *rainbow) black() []byte { return make([]byte, r.outputs*r.leds*4) }

// --8<-- [end:animation]

// --8<-- [start:session]
// session is the device, the mode it was in before us, and what to set again
// after a reconnect.
type session struct {
	c          *sledclient.Client
	t          target
	pskFile    string
	sameHost   bool
	brightness uint8
	prevMode   int // -1 until read
	anim       *rainbow
}

func within(d time.Duration) (context.Context, context.CancelFunc) {
	return context.WithTimeout(context.Background(), d)
}

// setup reads DEVICE_INFO, switches to PIXEL mode and sets the brightness.
func (s *session) setup() error {
	g, err := readInfo(s.c)
	if err != nil {
		return err
	}
	s.anim = newRainbow(int(g.Strips), int(g.LEDs))
	ctx, cancel := within(5 * time.Second)
	defer cancel()
	m, err := s.c.Mode(ctx)
	if err != nil {
		return err
	}
	if s.prevMode < 0 { // only the first time: after a reconnect the mode is ours
		s.prevMode = int(m.Mode)
		fmt.Printf("device mode %d\n", m.Mode)
	}
	if !m.OutputEnabled {
		fmt.Println("warning: the device's output is off; nothing will show")
	}
	if m.Mode != sled.ModePixel {
		if err := s.c.SetMode(ctx, sled.ModePixel); err != nil {
			return err
		}
	}
	return s.c.SetBrightness(ctx, s.brightness)
}

// --8<-- [end:session]

// --8<-- [start:reconnect]
// lost reports whether err means the session has ended.
func lost(err error) bool {
	return errors.Is(err, v1.ErrSessionDead) || errors.Is(err, v1.ErrDesync) ||
		errors.Is(err, v1.ErrNotEstablished)
}

// reconnect admits a new session, then sets everything up again. A Client
// does not admit twice, so this dials a new one, reading the key again.
func (s *session) reconnect(giveUpAfter time.Duration) error {
	s.c.Close()
	end := time.Now().Add(giveUpAfter)
	for {
		c, err := connect(s.t, s.pskFile, s.sameHost)
		if err == nil {
			s.c = c
			if err = s.setup(); err == nil {
				fmt.Println("reconnected")
				return nil
			}
			c.Close()
		}
		if time.Now().After(end) {
			return err
		}
		time.Sleep(time.Second)
	}
}

// --8<-- [end:reconnect]

// --8<-- [start:finish]
// finish blanks the LEDs and gives the device back in the mode we found it in.
func (s *session) finish(frameNo int64) {
	payload, _ := sled.PixelFrame(frameNo, 0, 0, s.anim.black())
	ctx, cancel := within(5 * time.Second)
	defer cancel()
	sendCtx, cancelSend := context.WithTimeout(ctx, time.Second) // wait for room
	err := s.c.Send(sendCtx, v1.CmdPixelFrame, payload, false)
	cancelSend()
	if err == nil {
		err = s.c.Ping(ctx) // answered: the black frame arrived
	}
	if err == nil && s.prevMode >= 0 && uint8(s.prevMode) != sled.ModePixel {
		err = s.c.SetMode(ctx, uint8(s.prevMode))
	}
	if err != nil {
		fmt.Fprintf(os.Stderr, "warning: while stopping: %v\n", err)
		return
	}
	fmt.Printf("sent black, device left in mode %d\n", s.prevMode)
}

// --8<-- [end:finish]

// --8<-- [start:stream]
// stream sends one frame per tick until stop is done or seconds have passed;
// when the device is not keeping up, it drops that frame.
func stream(stop context.Context, s *session, fps, seconds float64) error {
	period := time.Duration(float64(time.Second) / fps)
	start := time.Now()
	nextTick, lastReport := start, start
	var frameNo int64
	var sent, busy int
	defer func() {
		s.finish(frameNo)
		fmt.Printf("%d frames sent, %d dropped (device busy)\n", sent, busy)
	}()
	for seconds <= 0 || time.Since(start).Seconds() < seconds {
		select {
		case <-stop.Done():
			return nil
		case <-time.After(time.Until(nextTick)):
		}
		nextTick = nextTick.Add(period)
		if time.Now().After(nextTick) { // fell behind: skip, never catch up
			nextTick = time.Now().Add(period)
		}
		payload, err := sled.PixelFrame(frameNo, 0, 0, s.anim.frame(time.Since(start)))
		if err != nil {
			return err
		}
		ctx, cancel := within(period) // wait for room for one tick at most
		err = s.c.Send(ctx, v1.CmdPixelFrame, payload, false)
		cancel()
		switch {
		case err == nil:
			frameNo++
			sent++
		case errors.Is(err, v1.ErrSendQueueFull):
			busy++ // the newest frame comes next tick
		case lost(err):
			fmt.Println("session lost; reconnecting")
			if err := s.reconnect(30 * time.Second); err != nil {
				return err
			}
		default:
			return err
		}
		if time.Since(lastReport) >= 5*time.Second {
			fmt.Printf("%d frames sent, %d dropped (device busy)\n", sent, busy)
			lastReport = time.Now()
		}
	}
	return nil
}

// --8<-- [end:stream]

// --8<-- [start:main]
func main() {
	log.SetFlags(0)
	o := parseFlags()
	stop, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	if o.discover {
		found, err := discover()
		if err != nil {
			log.Fatal(err)
		}
		for _, f := range found {
			fmt.Printf("%s  %s  %s\n", label(f), f.Addr(), printable(f.Instance))
		}
		return
	}
	t, err := findDevice(o)
	if err != nil {
		log.Fatal(err)
	}
	c, err := connect(t, o.pskFile, o.sameHost)
	if err != nil {
		log.Fatal(err)
	}
	s := &session{c: c, t: t, pskFile: o.pskFile, sameHost: o.sameHost,
		brightness: uint8(o.brightness), prevMode: -1}
	defer func() { s.c.Close() }()
	if err := s.setup(); err != nil {
		log.Fatal(err)
	}
	if err := stream(stop, s, o.fps, o.seconds); err != nil {
		log.Fatal(err)
	}
}

// --8<-- [end:main]
