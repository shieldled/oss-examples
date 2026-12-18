# Security policy

These examples handle a ShieldNet installation's PSK and talk to devices on the network,
and readers copy them into their own programs, so we treat a weakness in them as a
security issue. Thank you for reporting one responsibly.

## Reporting a vulnerability

**Do not open a public issue, pull request or discussion for a vulnerability.**
Report it privately through GitHub's private vulnerability reporting: open the
repository's **Security** tab and choose **Report a vulnerability**. Only the
maintainers see the report, and we can discuss it, prepare a fix and publish an
advisory there before the details become public.

Please include the example and file, what an attacker can do and from where, the steps
that reproduce it, and any fix you suggest.

We aim to acknowledge a report within a few working days, to keep you informed while we
investigate and fix it, and to credit you in the advisory unless you prefer otherwise.
Please give us a reasonable time to release a fix before disclosing the issue publicly.

## Scope

In scope: the code in this repository, in particular how the examples read and keep the
PSK and how they handle what a device sends back.

Out of scope:

- weaknesses in the libraries the examples use, which are reported to
  [libshieldnet](https://github.com/shieldled/libshieldnet),
  [libshieldnet-client](https://github.com/shieldled/libshieldnet-client),
  [goshieldnet](https://github.com/shieldled/goshieldnet) or
  [pyshieldnet](https://github.com/shieldled/pyshieldnet), and in the protocol itself,
  which are reported to [shieldnet-protocol](https://github.com/shieldled/shieldnet-protocol);
- the emulated devices and `--same-host` options, which are for testing on one machine;
- denial of service by flooding the network;
- attacks that need the PSK.

## Supported versions

Security fixes go into the `main` branch.
