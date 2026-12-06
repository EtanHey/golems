# Actions YAML runtime

Vendored bundle of yaml 2.9.0 (ISC license beside it). Installed boundary hooks
resolve the generated module relative to their own tree, never a caller checkout
or external node_modules. Owner hooks-live pins and client releases both carry it.

Built with Bun 1.4.3 from the installed yaml 2.9.0 dependency.
Bundle SHA-256: `5f176541e37c6f92c7efb5cb13009dd0ae6fc45546fc50891c3c4e9c40a292e1`.

Regenerate from that exact dependency version, then run the route tests:

```sh
node -e "if (require('yaml/package.json').version !== '2.9.0') process.exit(1)"
bun build scripts/lib/vendor/actions-yaml.entry.mjs --target=node --format=esm --minify --outfile scripts/lib/vendor/actions-yaml.generated.mjs
cp node_modules/yaml/LICENSE scripts/lib/vendor/actions-yaml.generated.LICENSE
```

Upstream license: https://github.com/eemeli/yaml/blob/v2.9.0/LICENSE
Original upstream LICENSE SHA-256: `5bba27375d93e9119f76c1015f7672cf9ad5f70952296e0842fb2243d6376869` (738 bytes, verified from v2.9.0 tag).
The permission/disclaimer text is verbatim. Lead ruling 2 (2026-12-07) retains
`Copyright Eemeli Aro`, elides only the contact email, and links the full notice
to satisfy the installed publication guard. This supersedes ruling 1's proposed
exact-path exception (receipt-ajv precedent); the allowlist remains unchanged.
After regeneration, apply this notice-only transformation before committing.
