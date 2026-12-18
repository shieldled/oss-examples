# ShieldLED examples

The example code from the [ShieldLED open-source documentation](https://oss.shieldled.com/):
small, tested programs that talk ShieldNet to a ShieldLED device, or to an emulated one
when you have no hardware. Each folder belongs to a guide, which explains the code line by
line.

| Folder | What it is | Guide |
|---|---|---|
| [`first-stream`](first-stream) | Light a strip from Python: one colour, then a moving rainbow. Includes a pretend device and `discover.py` | [Your first stream](https://oss.shieldled.com/getting-started/first-stream/) |
| [`python-client`](python-client) | A controller in Python, with pyshieldnet | [Write a controller in Python](https://oss.shieldled.com/tutorials/python-client/) |
| [`c-client`](c-client) | A controller in C, with libshieldnet-client | [Write a controller in C](https://oss.shieldled.com/tutorials/c-client/) |
| [`go-client`](go-client) | A controller in Go, with goshieldnet | [Write a controller in Go](https://oss.shieldled.com/tutorials/go-client/) |
| [`device`](device) | A ShieldNet device for Linux, with libshieldnet, that prints the frames it receives | [Build your own device](https://oss.shieldled.com/tutorials/build-device/) |
| [`without-hardware`](without-hardware) | Test a controller with pytest against an emulated device, in one process or across two Docker containers | [Test without hardware](https://oss.shieldled.com/tutorials/without-hardware/) |

```sh
git clone https://github.com/shieldled/oss-examples.git
cd oss-examples/first-stream
```

Each folder has a `test.sh` that runs its example end to end, against an emulated device. What
each one needs (Python, a C compiler and libsodium, Go, Docker) is listed in its guide.

The examples use the address 192.168.1.50 and keys made with `openssl rand -hex 32`. Use
your own device's address, and never commit a real key.

## License

Apache License 2.0; see [LICENSE](LICENSE).
