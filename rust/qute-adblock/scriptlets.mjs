// SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
//
// SPDX-License-Identifier: GPL-3.0-or-later

// Turn the scriptlets and redirect resources of uBlock Origin into resources
// for the adblock engine:
//
//     node scriptlets.mjs <uBlock checkout> > python/qute_adblock/scriptlets.json
//
// uBlock Origin ships its scriptlets as JavaScript modules, the engine wants
// the source of each function with its name, aliases and dependencies.
//
// The redirect resources are what `$redirect=...` rules replace a request
// with (e.g. a script defining the API of an ad network without doing
// anything). Those are plain files, with their aliases in a module.

import fs from 'node:fs';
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

const mimeTypes = {
    '.css': 'text/css',
    '.gif': 'image/gif',
    '.html': 'text/html',
    '.js': 'application/javascript',
    '.json': 'application/json',
    '.mp3': 'audio/mp3',
    '.mp4': 'video/mp4',
    '.png': 'image/png',
    '.txt': 'text/plain',
    '.xml': 'text/xml',
    // "empty"
    '': 'text/plain',
};

const { default: redirectResources } = await import(
    pathToFileURL(path.join(root, 'src/js/redirect-resources.js')));
const known = new Set(resources.flatMap((res) => [res.name, ...res.aliases]));
let redirects = 0;

for (const [name, details] of redirectResources) {
    const mime = mimeTypes[path.extname(name)];
    // Pages which are part of uBlock Origin's UI have parameters.
    // Some resources are scriptlets at the same time, which we have already.
    if (mime !== undefined && !details.params && !known.has(name)) {
        const aliases = [details.alias || []].flat().filter(
            (alias) => !known.has(alias));
        resources.push({
            name,
            aliases,
            kind: { mime },
            content: fs.readFileSync(
                path.join(root, 'src/web_accessible_resources', name),
            ).toString('base64'),
        });
        known.add(name);
        aliases.forEach((alias) => known.add(alias));
        redirects += 1;
    }
}

if (redirects === 0) {
    throw new Error('No redirect resources found');
}
process.stdout.write(JSON.stringify(resources));
