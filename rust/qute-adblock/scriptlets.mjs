// SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
//
// SPDX-License-Identifier: GPL-3.0-or-later

// Turn the scriptlets of uBlock Origin into resources for the adblock engine:
//
//     node scriptlets.mjs <uBlock checkout> > python/qute_adblock/scriptlets.json
//
// uBlock Origin ships its scriptlets as JavaScript modules, the engine wants
// the source of each function with its name, aliases and dependencies.

import path from 'node:path';
import { pathToFileURL } from 'node:url';

const root = process.argv[2];
if (!root) {
    console.error('Usage: node scriptlets.mjs <uBlock checkout>');
    process.exit(1);
}

const { builtinScriptlets } = await import(
    pathToFileURL(path.join(root, 'src/js/resources/scriptlets.js')));

const resources = builtinScriptlets.map((scriptlet) => {
    // Scriptlets which rules can use are named *.js, their helpers *.fn.
    const injectable = scriptlet.name.endsWith('.js');
    const source = scriptlet.fn.toString();
    if (injectable && !source.startsWith('function ')) {
        // The engine calls them by the name it finds there.
        throw new Error(`${scriptlet.name} is not a plain function`);
    }
    return {
        name: scriptlet.name,
        aliases: scriptlet.aliases || [],
        kind: { mime: injectable ? 'application/javascript' : 'fn/javascript' },
        content: Buffer.from(source).toString('base64'),
        dependencies: scriptlet.dependencies || [],
        // Only usable by rules of lists added with trusted=True.
        permission: scriptlet.requiresTrust === true ? 1 : 0,
    };
});

if (resources.length === 0) {
    throw new Error('No scriptlets found');
}
process.stdout.write(JSON.stringify(resources));
