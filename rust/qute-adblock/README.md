# qute-adblock

Python bindings for [Brave's adblock engine](https://github.com/brave/adblock-rust),
bundled with the scriptlets of [uBlock Origin](https://github.com/gorhill/uBlock).
qutebrowser uses them in `qutebrowser/components/braveadblock.py`.

The Nix flake of qutebrowser builds this package. To build it by hand, you need
Rust, [maturin](https://www.maturin.rs/), Node.js and a checkout of uBlock
Origin:

    node scriptlets.mjs /path/to/uBlock > python/qute_adblock/scriptlets.json
    maturin build --release

This also puts the redirect resources of uBlock Origin into that file. Without
the first step the package still works, but `##+js(...)` rules of the adblock
lists have no effect, and `$redirect` rules block requests instead of
replacing them.

## Updating

- The engine: bump `adblock` in `Cargo.toml` and run `cargo update`. Data
  serialized by another version of the engine can't be read anymore, which
  qutebrowser handles by fetching the lists again.
- The scriptlets and redirect resources: `nix flake update ublock-origin` in
  the root of the repository, which gets the current state of uBlock Origin.
  The adblock lists start to use new scriptlets soon after uBlock Origin got
  them, and rules using one we don't have are ignored, so this is worth doing
  every now and then. `scriptlets.mjs` fails if uBlock Origin changed how it
  defines them.

Some kinds of rules the engine doesn't know are turned into ones it does
before it gets a list: `src/directives.rs` (`!#if`), `src/denyallow.rs`
(`$denyallow`) and `src/popups.rs` (`$popup`, which are kept in a second
engine).

`src/escapes.rs` works around a bug of the engine, and can go once the engine
returns the arguments of procedural rules (e.g. `:has-text(/\s\d/)`) unchanged.
