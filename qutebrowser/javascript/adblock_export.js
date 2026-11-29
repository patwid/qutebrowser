// SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
//
// SPDX-License-Identifier: GPL-3.0-or-later

/**
 * Turn the scriptlets and redirect resources of uBlock Origin into resources
 * for the adblock engine.
 *
 * This is a module running in a page of its own (see
 * browser/webengine/adblockresources.py), with the sources of uBlock Origin
 * available next to it:
 *
 * - uBlock Origin has its scriptlets as JavaScript modules, the engine wants
 *   the source of each function with its name, aliases and dependencies.
 * - The redirect resources are what `$redirect=...` rules replace a request
 *   with (e.g. a script defining the API of an ad network without doing
 *   anything). Those are plain files, with their aliases in a module.
 *
 * The outcome ends up in window.qute_export (as JSON) or
 * window.qute_export_error, and the title of the page tells which one.
 */

const mime_types = {
    "css": "text/css",
    "gif": "image/gif",
    "html": "text/html",
    "js": "application/javascript",
    "json": "application/json",
    "mp3": "audio/mp3",
    "mp4": "video/mp4",
    "png": "image/png",
    "txt": "text/plain",
    "xml": "text/xml",
    // "empty"
    "": "text/plain",
};

function to_base64(bytes) {
    let binary = "";
    const chunk_size = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk_size) {
        binary += String.fromCharCode(...bytes.subarray(i, i + chunk_size));
    }
    return btoa(binary);
}

function extension(name) {
    const index = name.lastIndexOf(".");
    return index === -1 ? "" : name.slice(index + 1);
}

async function scriptlet_resources() {
    const {builtinScriptlets} = await import("./src/js/resources/scriptlets.js");
    const encoder = new TextEncoder();

    const resources = builtinScriptlets.map((scriptlet) => {
        // Scriptlets which rules can use are named *.js, their helpers *.fn.
        const injectable = scriptlet.name.endsWith(".js");
        const source = scriptlet.fn.toString();
        if (injectable && !source.startsWith("function ")) {
            // The engine calls them by the name it finds there.
            throw new Error(`${scriptlet.name} is not a plain function`);
        }
        return {
            "name": scriptlet.name,
            "aliases": scriptlet.aliases || [],
            "kind": {
                "mime": injectable ? "application/javascript" : "fn/javascript",
            },
            "content": to_base64(encoder.encode(source)),
            "dependencies": scriptlet.dependencies || [],
            // Only usable by rules of lists we trust.
            "permission": scriptlet.requiresTrust === true ? 1 : 0,
        };
    });

    if (resources.length === 0) {
        throw new Error("No scriptlets found");
    }
    return resources;
}

async function redirect_resources(known) {
    const {"default": redirects} = await import(
        "./src/js/redirect-resources.js");
    const resources = [];

    for (const [name, details] of redirects) {
        const mime = mime_types[extension(name)];
        // Pages which are part of uBlock Origin's UI have parameters. Some
        // resources are scriptlets at the same time, which we have already.
        if (mime !== undefined && !details.params && !known.has(name)) {
            const aliases = [details.alias || []].flat().filter(
                (alias) => !known.has(alias));
            // eslint-disable-next-line no-await-in-loop
            const response = await fetch(
                `./src/web_accessible_resources/${name}`);
            if (!response.ok) {
                throw new Error(`Getting ${name} failed`);
            }
            // eslint-disable-next-line no-await-in-loop
            const content = new Uint8Array(await response.arrayBuffer());
            resources.push({
                name,
                aliases,
                "kind": {mime},
                "content": to_base64(content),
            });
            known.add(name);
            aliases.forEach((alias) => known.add(alias));
        }
    }

    if (resources.length === 0) {
        throw new Error("No redirect resources found");
    }
    return resources;
}

async function export_resources() {
    const scriptlets = await scriptlet_resources();
    const known = new Set(
        scriptlets.flatMap((res) => [res.name, ...res.aliases]));
    const redirects = await redirect_resources(known);
    return [...scriptlets, ...redirects];
}

export_resources().then((resources) => {
    window.qute_export = JSON.stringify(resources);
    document.title = "done";
}, (err) => {
    window.qute_export_error = String(err);
    document.title = "failed";
});
