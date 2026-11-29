import { safeSelf } from './safe-self.js';

function parseConstant(raw) {
    const known = {
        'true': true,
        'false': false,
        'null': null,
        'undefined': undefined,
    };
    return raw in known ? known[raw] : raw;
}

function setConstant(name = '', raw = '') {
    const safe = safeSelf();
    const value = parseConstant(raw);
    safe.defineProperty(window, name, {
        get() {
            return value;
        },
        set() {
            // Stays what we set it to
        },
    });
}

function trustedSetConstant(name = '', raw = '') {
    const safe = safeSelf();
    const value = raw.startsWith('json:') ? JSON.parse(raw.slice(5)) : raw;
    safe.defineProperty(window, name, {
        get() {
            return value;
        },
        set() {
            // Stays what we set it to
        },
    });
}

function abortOnPropertyRead(name = '') {
    const safe = safeSelf();
    safe.defineProperty(window, name, {
        get() {
            throw new ReferenceError(name);
        },
    });
}

function preventSetTimeout(needle = '') {
    const safe = safeSelf();
    const regex = new RegExp(needle.slice(1, -1));
    const original = window.setTimeout;
    window.setTimeout = function(callback, ...args) {
        if (safe.RegExp_test.call(regex, String(callback))) {
            return 0;
        }
        return original.call(window, callback, ...args);
    };
}

export const builtinScriptlets = [
    {
        name: 'safe-self.fn',
        fn: safeSelf,
    },
    {
        name: 'parse-constant.fn',
        fn: parseConstant,
    },
    {
        name: 'set-constant.js',
        aliases: ['set.js'],
        fn: setConstant,
        dependencies: ['safe-self.fn', 'parse-constant.fn'],
    },
    {
        name: 'trusted-set-constant.js',
        requiresTrust: true,
        fn: trustedSetConstant,
        dependencies: ['safe-self.fn'],
    },
    {
        name: 'abort-on-property-read.js',
        aliases: ['aopr.js'],
        fn: abortOnPropertyRead,
        dependencies: ['safe-self.fn'],
    },
    {
        name: 'prevent-setTimeout.js',
        aliases: ['no-setTimeout-if.js', 'nostif.js'],
        fn: preventSetTimeout,
        dependencies: ['safe-self.fn'],
    },
];
