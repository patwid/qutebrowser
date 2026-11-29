# qute-adblock

Python bindings for [Brave's adblock engine](https://github.com/brave/adblock-rust).
qutebrowser uses them in `qutebrowser/components/braveadblock.py`.

The Nix flake of qutebrowser builds this package. To build it by hand, you need
Rust and [maturin](https://www.maturin.rs/):

    maturin build --release

The scriptlets and redirect resources of
[uBlock Origin](https://github.com/gorhill/uBlock) which rules can use are not
part of this package: qutebrowser gets them along with the adblock lists (see
`qutebrowser/browser/webengine/adblockresources.py`), and passes them to
`Engine.use_resources()`.

## Updating

To update the engine, bump `adblock` in `Cargo.toml` and run `cargo update`.
Data serialized by another version of the engine can't be read anymore, which
qutebrowser handles by fetching the lists again.

Some kinds of rules the engine doesn't know are turned into ones it does
before it gets a list: `src/directives.rs` (`!#if`), `src/denyallow.rs`
(`$denyallow`) and `src/popups.rs` (`$popup`, which are kept in a second
engine).

`src/escapes.rs` works around a bug of the engine, and can go once the engine
returns the arguments of procedural rules (e.g. `:has-text(/\s\d/)`) unchanged.
