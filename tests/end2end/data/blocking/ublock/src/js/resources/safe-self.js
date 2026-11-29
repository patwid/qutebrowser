// A helper other scriptlets depend on, in a module of its own like in
// uBlock Origin.
export function safeSelf() {
    return {
        'RegExp_test': RegExp.prototype.test,
        'defineProperty': Object.defineProperty.bind(Object),
    };
}
