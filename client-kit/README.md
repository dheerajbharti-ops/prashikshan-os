# Offline client kit

Files PCs on a private network need, served from the appliance's **Downloads** page (full edition). The appliance never fetches anything: the kit is made on a connected machine and carried across.

| File | What | Licence |
|---|---|---|
| Vault browser extension, Firefox (`.xpi`) | Fills in lab sign-ins from the vault | GPL-3.0 |
| Vault browser extension, Edge (`.crx`) | The same, for Edge | GPL-3.0 |
| Chat desktop app for Windows (`.msi`) | Optional; chat also works in the browser | Apache-2.0 |
| `it-pack/` | Templates for IT: Firefox `policies.json`, Edge policy, Group Policy notes | this product's licence |

Phone apps and Chrome are out of scope.

## Making the kit

On a connected machine with `curl`, `python3` and `sha256sum`:

```sh
scripts/make-client-kit.sh /path/to/client-kit
```

It downloads exactly the pinned files (the vault extension for Firefox and Edge, the chat desktop app), checks each against its pinned SHA-256, and writes `manifest.json` (name, version, size, SHA-256, licence), `SHA256SUMS` and a copy of `it-pack/`. Run it with `--help` for the options. The pins are at the top of the script.

## Bringing it in

Copy the whole folder to the appliance as `<data>/client-kit/` (in the standard install, `/srv/data/app/client-kit/`). Nothing needs restarting. The Downloads page lists the files with their checksums.

## What IT does with it

The Super Admin downloads `policies.json`, `edge-extension-policy.reg` and the notes from the Downloads page; they are filled in with the appliance's own addresses. The notes explain Group Policy for both browsers and the limits (Edge installs from this server only on domain-joined PCs; the vault address in the extension can be set by policy only where the extension version supports it).

Nothing here is specific to an organisation: names and addresses come from the running server.
