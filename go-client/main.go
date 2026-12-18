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

// The most pixel bytes this client sends in one frame, whatever the device takes:
// connect lets a message reach v1.MaxMsgPayloadDefault bytes, its 16-byte tag included.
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
// connect reads the key, admits a session and wipes the key again.
func connect(t target, pskFile string, sameHost bool) (*v1.Client, error) {
	psk, err := loadPSK(pskFile)
	if err != nil {
		return nil, err
	}
	local := sledclient.LocalPrefixes() // a datagram from our own address is refused
	if sameHost {
		local = nil
	}
	cli, err := v1.NewClient(t.addr, psk, t.deviceID[:], local)
	clear(psk) // NewClient has derived the keys it needs
	if err != nil {
		return nil, err
	}
	cli.SendQueueMax = v1.SendQueueMaxDefault + 20 // room for the largest message's header
	if err := admit(cli); err != nil {
		cli.Close()
		return nil, err
	}
	return cli, nil
}

// admit is one admission: its first message is a PING, padded like every
// command but pixel frames, and the session is ours once the device answers it.
func admit(cli *v1.Client) error {
	if err := cli.TakeControlAppPadded(v1.CmdPing, nil); err != nil {
		return fmt.Errorf("take control: %w", err)
	}
	_, err := await(cli, v1.CmdPing)
	return err
}

// ask sends a command padded, so its length does not tell which one it is,
// and waits for the answer.
func ask(cli *v1.Client, kind uint32, payload []byte) (sledclient.Reply, error) {
	if err := cli.SendAppPadded(kind, payload); err != nil {
		return sledclient.Reply{}, err
	}
	return await(cli, kind)
}

// await reads until the ACK of the last message sent, for 5 seconds at most.
// Answers are matched by message number; a refusal is an error.
func await(cli *v1.Client, kind uint32) (sledclient.Reply, error) {
	r, err := sledclient.Await(cli, cli.LastTxNum(), uint8(kind), time.Now().Add(5*time.Second), nil)
	if err != nil {
		return r, err
	}
	return r, r.Err()
}

// --8<-- [end:connect]

// --8<-- [start:info]
// readInfo asks what the device is, checks that it takes pixel frames and that
// a whole frame fits in one.
func readInfo(cli *v1.Client) (sled.Geometry, error) {
	r, err := ask(cli, v1.CmdGetDeviceInfo, nil)
	if err != nil {
		return sled.Geometry{}, err
	}
	if r.Kind != v1.RespDeviceInfo {
		return sled.Geometry{}, sledclient.ErrNoResponsePayload
	}
	fields, err := sled.DecodeDeviceInfo(r.Typed)
	if err != nil {
		return sled.Geometry{}, err
	}
	if !sled.HasCapability(fields, "pixel") {
		return sled.Geometry{}, errors.New("the device does not take pixel frames")
	}
	g, err := sled.DecodeGeometry(fields) // a bad field is an error, never guessed at
	if err != nil {
		return g, err
	}
	// envelope is the largest message the device takes: nothing sent may exceed it.
	if err := cli.SetPeerReceiveBound(int(g.Envelope)); err != nil {
		return g, err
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
	cli        *v1.Client
	brightness uint8
	prevMode   int // -1 until read
	anim       *rainbow
}

// setup reads DEVICE_INFO, switches to PIXEL mode and sets the brightness.
func (s *session) setup() error {
	g, err := readInfo(s.cli)
	if err != nil {
		return err
	}
	s.anim = newRainbow(int(g.Strips), int(g.LEDs))
	r, err := ask(s.cli, v1.CmdGetMode, nil)
	if err != nil {
		return err
	}
	m, err := sled.DecodeMode(r.Ack.Detail) // the answer rides in the ACK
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
		if _, err := ask(s.cli, v1.CmdSetMode, []byte{sled.ModePixel}); err != nil {
			return err
		}
	}
	_, err = ask(s.cli, v1.CmdSetBrightness, []byte{s.brightness})
	return err
}

// --8<-- [end:session]

// --8<-- [start:reconnect]
// lost reports whether err means the session has ended.
func lost(err error) bool {
	return errors.Is(err, v1.ErrSessionDead) || errors.Is(err, v1.ErrDesync) ||
		errors.Is(err, v1.ErrNotEstablished)
}

// reconnect admits a new session, then sets everything up again. Admission is
// one attempt, so retrying is up to us; the client keeps its keys between
// sessions, and EndSession makes it ready to admit again.
func (s *session) reconnect(giveUpAfter time.Duration) error {
	end := time.Now().Add(giveUpAfter)
	for {
		s.cli.EndSession() // whatever is left of the old session
		err := admit(s.cli)
		if err == nil {
			if err = s.setup(); err == nil {
				fmt.Println("reconnected")
				return nil
			}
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
	ctx, cancel := context.WithTimeout(context.Background(), time.Second) // wait for room
	err := s.cli.SendAppCompressedContext(ctx, v1.CmdPixelFrame, payload)
	cancel()
	if err == nil {
		_, err = ask(s.cli, v1.CmdPing, nil) // answered: the black frame arrived
	}
	if err == nil && s.prevMode >= 0 && uint8(s.prevMode) != sled.ModePixel {
		_, err = ask(s.cli, v1.CmdSetMode, []byte{uint8(s.prevMode)})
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
		// Compressed, never padded: LED content compresses well, and the rate
		// cannot afford padding. Wait for room for one tick at most.
		ctx, cancel := context.WithTimeout(context.Background(), period)
		err = s.cli.SendAppCompressedContext(ctx, v1.CmdPixelFrame, payload)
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
	cli, err := connect(t, o.pskFile, o.sameHost)
	if err != nil {
		log.Fatal(err)
	}
	defer cli.Close() // ends the session too
	s := &session{cli: cli, brightness: uint8(o.brightness), prevMode: -1}
	if err := s.setup(); err != nil {
		log.Fatal(err)
	}
	if err := stream(stop, s, o.fps, o.seconds); err != nil {
		log.Fatal(err)
	}
}

// --8<-- [end:main]
