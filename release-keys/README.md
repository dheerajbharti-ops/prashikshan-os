# Release keys

Public keys (`*.pem`) that sign update bundles go here. `scripts/install.sh` copies them to `/etc/prashikshan/release-keys/`, where `scripts/update.sh` trusts them.

This repository ships no key. To sign your own updates, make a key pair with `scripts/make-update.sh` (see its header), keep the private key off the server, and put the public key here or straight into `/etc/prashikshan/release-keys/`.
