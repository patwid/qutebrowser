// SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
//
// SPDX-License-Identifier: GPL-3.0-or-later

/**
 * Hide page elements matched by the cosmetic rules of the adblock lists.
 *
 * The rules are held by the adblock engine on the Python side, which we talk
 * to over a QWebChannel (see browser/webengine/cosmetic.py):
 *
 * - When the document is created, we ask for the rules applying to its URL,
 *   and add them to a stylesheet of our own.
 * - The lists also contain thousands of generic rules for a single class or
 *   ID. Rather than adding all of them to every page, we collect the classes
 *   and IDs showing up in the document, and ask which of them should be
 *   hidden.
 * - Procedural rules pick elements in ways CSS can't (e.g. by their text), or
 *   do something else than hiding them (e.g. removing them). We look for
 *   their elements ourselves, again whenever the document changed.
 *
 * There is no way for us to add a stylesheet the page has no say about (like
 * the user stylesheets of other browsers), ours is one of its own. To still
 * win against what the page wants an element to look like, our rules are in a
 * cascade layer: With !important, a rule in a layer beats any rule outside of
 * layers. Only a page using layers itself for that (or setting an !important
 * style on the element itself) can get around this. As the page can drop our
 * stylesheet, we regularly check whether it's still there.
 *
 * The channel is only available to the main frame. In other frames, we get
 * the same with requests to a URL only we know instead, which are answered
 * based on the origin of the frame.
 *
 * The channel is shared by all documents loaded in a tab, so when a document
 * gets replaced while it's waiting for an answer, the answer ends up at the
 * new document. Thus, every request carries a token of the document asking,
 * which is part of the answer. With an answer for another document, we ask
 * again.
 */

"use strict";

window._qutebrowser.cosmetic = (function() {
    const funcs = {};

    const hide_declaration = "{ display: none !important; }";
    // How long to collect classes and IDs before asking about them (ms).
    const batch_delay = 50;
    // How often to ask again after getting an answer for another document.
    const max_tries = 5;
    // How long to wait at least before running the procedural rules again
    // (ms), and how much longer than they took to run.
    const procedural_delay = 100;
    const procedural_backoff = 20;
    // What frames request to get their rules, followed by what they want.
    // Set by cosmetic.py.
    const frame_url = "{{FRAME_URL}}";
    // How many classes and IDs a frame asks about with a single request.
    const frame_batch_size = 200;

    const token = `${Date.now()}-${Math.random()}`;
    // Set on elements matched by a procedural rule, so that our stylesheet
    // applies to them. Followed by the index of the rule for those with a
    // style of their own.
    const marker = `qute-${Math.random().toString(36).slice(2)}`;
    // The cascade layer our rules are in, not to be guessed by the page.
    const layer = `${marker}-layer`;
    // How often to check whether our stylesheet is still in use (ms).
    const adopt_interval = 1000;

    let bridge = null;
    let sheet = null;
    let observer = null;
    let last_url = null;
    let batch_timer = null;
    let seen_classes = new Set();
    let seen_ids = new Set();
    let new_classes = [];
    let new_ids = [];
    let generic = false;
    let procedural = [];
    let procedural_timer = null;
    // Whether the document changed while procedural_timer was running.
    let procedural_pending = false;
    let adopt_timer = null;

    // Make the page use our stylesheet, also after it replaced the list.
    function adopt_sheet() {
        if (sheet !== null && !document.adoptedStyleSheets.includes(sheet)) {
            document.adoptedStyleSheets = [
                ...document.adoptedStyleSheets, sheet];
        }
    }

    function add_rules(rules) {
        adopt_sheet();
        for (const rule of rules) {
            try {
                // A selector the engine doesn't support has no effect.
                sheet.insertRule(
                    `@layer ${layer} { ${rule} }`, sheet.cssRules.length);
            } catch (err) {
                // More than a rule, skip it.
            }
        }
    }

    function ask_about(request, tries = max_tries) {
        bridge.generic_selectors(request, (json) => {
            const answer = JSON.parse(json);
            if (answer.token !== token) {
                if (tries > 1) {
                    ask_about(request, tries - 1);
                }
                return;
            }
            add_rules(answer.selectors.map(
                (selector) => `${selector} ${hide_declaration}`));
        });
    }

    function ask_about_new() {
        batch_timer = null;
        if (!new_classes.length && !new_ids.length) {
            return;
        }
        ask_about(JSON.stringify({
            token,
            "classes": new_classes,
            "ids": new_ids,
        }));
        new_classes = [];
        new_ids = [];
    }

    function collect_element(elem) {
        if (elem.nodeType !== Node.ELEMENT_NODE) {
            return;
        }
        for (const name of elem.classList) {
            if (!seen_classes.has(name)) {
                seen_classes.add(name);
                new_classes.push(name);
            }
        }
        // SVG elements have an ID which isn't a string
        if (typeof elem.id === "string" && elem.id &&
                !seen_ids.has(elem.id)) {
            seen_ids.add(elem.id);
            new_ids.push(elem.id);
        }
    }

    function collect_tree(root) {
        if (root.nodeType !== Node.ELEMENT_NODE) {
            return;
        }
        collect_element(root);
        for (const elem of root.querySelectorAll("[class], [id]")) {
            collect_element(elem);
        }
    }

    // Get a function telling whether a string matches the argument of a
    // rule, which is either some text to be contained, or a /regex/.
    function text_matcher(arg) {
        const regex = (/^\/(.+)\/([a-z]*)$/u).exec(arg);
        if (regex) {
            const compiled = new RegExp(regex[1], regex[2]);
            return (text) => {
                compiled.lastIndex = 0;
                return compiled.test(text);
            };
        }
        return (text) => text.includes(arg);
    }

    // Like text_matcher, but text has to match as a whole.
    function value_matcher(arg) {
        if ((/^\/.+\/[a-z]*$/u).test(arg)) {
            return text_matcher(arg);
        }
        return (text) => text === arg;
    }

    function unquote(text) {
        const quoted = (/^(["'])(.*)\1$/u).exec(text);
        return quoted ? quoted[2] : text;
    }

    // The elements a selector relative to an element stands for: Starting
    // with a combinator it's about other elements, otherwise it's another
    // condition for the element itself.
    function relative_elements(elem, selector) {
        const trimmed = selector.trimStart();
        if (selector !== trimmed || trimmed.startsWith(">")) {
            return Array.from(elem.querySelectorAll(`:scope ${trimmed}`));
        }
        if (trimmed.startsWith("+") || trimmed.startsWith("~")) {
            const parent = elem.parentElement;
            if (!parent) {
                return [];
            }
            const index = Array.prototype.indexOf.call(parent.children, elem);
            return Array.from(parent.querySelectorAll(
                `:scope > :nth-child(${index + 1}) ${trimmed}`));
        }
        return elem.matches(trimmed) ? [elem] : [];
    }

    function xpath_elements(context, expression) {
        const result = document.evaluate(
            expression, context, null,
            XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
        const elems = [];
        for (let i = 0; i < result.snapshotLength; i++) {
            const node = result.snapshotItem(i);
            if (node.nodeType === Node.ELEMENT_NODE) {
                elems.push(node);
            }
        }
        return elems;
    }

    // A step keeping an element if it passes the given test.
    function condition(test) {
        return (elem) => (test(elem) ? [elem] : []);
    }

    function matches_css(pseudo) {
        return (arg) => {
            const split = arg.indexOf(":");
            const property = arg.slice(0, split).trim();
            const matches = value_matcher(arg.slice(split + 1).trim());
            return condition((elem) => matches(
                window.getComputedStyle(elem, pseudo)
                    .getPropertyValue(property)));
        };
    }

    // Each of those gets the argument of a step in the selector of a
    // procedural rule, and returns a function getting the elements this step
    // leads to from a single element.
    const operators = {
        "css-selector": (arg) => (elem) => relative_elements(elem, arg),
        "has-text": (arg) => {
            const matches = text_matcher(arg);
            return condition((elem) => matches(elem.textContent));
        },
        "matches-attr": (arg) => {
            const split = arg.indexOf("=");
            const name = value_matcher(
                unquote(split === -1 ? arg : arg.slice(0, split)));
            const value = split === -1 ?
                () => true :
                value_matcher(unquote(arg.slice(split + 1)));
            return condition((elem) => Array.from(elem.attributes).some(
                (attr) => name(attr.name) && value(attr.value)));
        },
        "matches-css": matches_css(null),
        "matches-css-before": matches_css("::before"),
        "matches-css-after": matches_css("::after"),
        "matches-path": (arg) => {
            const matches = text_matcher(arg);
            return condition(() => matches(
                window.location.pathname + window.location.search));
        },
        "min-text-length": (arg) => {
            const length = parseInt(arg, 10);
            return condition((elem) => elem.textContent.length >= length);
        },
        "upward": (arg) => {
            const levels = (/^\d+$/u).test(arg) ? parseInt(arg, 10) : null;
            return (elem) => {
                let found = elem.parentElement;
                if (levels === null) {
                    found = found && found.closest(arg);
                } else {
                    for (let i = 1; i < levels && found; i++) {
                        found = found.parentElement;
                    }
                }
                return found ? [found] : [];
            };
        },
        "xpath": (arg) => (elem) => xpath_elements(elem, arg),
    };

    // What a step means at the beginning of a selector, where there is no
    // element to start from yet.
    function first_elements(step) {
        switch (step.type) {
        case "css-selector":
            return Array.from(document.querySelectorAll(step.arg));
        case "xpath":
            return xpath_elements(document, step.arg);
        case "matches-path":
            // A condition for the page, not for an element. Other than
            // that, the rule is about what follows.
            return step.run(document.documentElement).length ? null : [];
        default:
            return [];
        }
    }

    function procedural_elements(rule) {
        // null: The whole document
        let elems = null;
        for (const step of rule.steps) {
            if (elems === null) {
                elems = first_elements(step);
            } else {
                elems = Array.from(new Set(elems.flatMap(step.run)));
            }
            if (elems !== null && !elems.length) {
                break;
            }
        }
        return elems || [];
    }

    const actions = {
        "remove": (elem) => elem.remove(),
        "remove-attr": (elem, arg) => elem.removeAttribute(arg),
        "remove-class": (elem, arg) => elem.classList.remove(arg),
    };

    function run_procedural() {
        procedural_timer = null;
        const started = performance.now();
        // By attribute, as multiple rules can hide the same element.
        const marked = new Map();
        for (const rule of procedural) {
            let elems = [];
            try {
                elems = procedural_elements(rule);
            } catch (err) {
                // A selector or expression the engine doesn't support.
            }
            if (rule.attribute === null) {
                for (const elem of elems) {
                    rule.act(elem, rule.arg);
                }
            } else {
                if (!marked.has(rule.attribute)) {
                    marked.set(rule.attribute, new Set());
                }
                for (const elem of elems) {
                    marked.get(rule.attribute).add(elem);
                }
            }
        }
        for (const [attribute, elems] of marked) {
            // Also show elements again which don't match anymore.
            for (const elem of document.querySelectorAll(`[${attribute}]`)) {
                if (!elems.has(elem)) {
                    elem.removeAttribute(attribute);
                }
            }
            for (const elem of elems) {
                if (!elem.hasAttribute(attribute)) {
                    elem.setAttribute(attribute, "");
                }
            }
        }
        return performance.now() - started;
    }

    function schedule_procedural(delay = procedural_delay) {
        if (!procedural.length) {
            return;
        }
        if (procedural_timer !== null) {
            procedural_pending = true;
            return;
        }
        procedural_timer = setTimeout(() => {
            procedural_pending = false;
            const pause = run_procedural() * procedural_backoff;
            if (pause > procedural_delay) {
                // Slow rules or a huge page: Don't let further changes
                // trigger another run right away.
                procedural_timer = setTimeout(() => {
                    procedural_timer = null;
                    if (procedural_pending) {
                        schedule_procedural(0);
                    }
                }, pause);
            }
        }, delay);
    }

    // Undo what run_procedural() did to hide or style elements.
    function unmark_all() {
        const attributes = new Set(procedural.map((rule) => rule.attribute));
        attributes.delete(null);
        for (const attribute of attributes) {
            for (const elem of document.querySelectorAll(`[${attribute}]`)) {
                elem.removeAttribute(attribute);
            }
        }
    }

    // Turn a procedural rule we got into what run_procedural() needs, adding
    // the CSS it needs. Returns null if there is nothing left to do for
    // run_procedural(), or if we don't know how to handle the rule.
    function compile_rule(rule, index, css) {
        const action = rule.action || {"type": "hide"};
        const compiled = {"attribute": null, "arg": action.arg};

        if (action.type === "hide") {
            compiled.attribute = marker;
        } else if (action.type === "style") {
            if (rule.selector.length === 1 &&
                    rule.selector[0].type === "css-selector") {
                // Nothing but CSS.
                css.push(`${rule.selector[0].arg} { ${action.arg} }`);
                return null;
            }
            compiled.attribute = `${marker}-${index}`;
            css.push(`[${compiled.attribute}] { ${action.arg} }`);
        } else if (action.type in actions) {
            compiled.act = actions[action.type];
        } else {
            return null;
        }

        try {
            compiled.steps = rule.selector.map((step) => ({
                "type": step.type,
                "arg": step.arg,
                "run": operators[step.type](step.arg),
            }));
        } catch (err) {
            // An unknown operator or an invalid argument.
            return null;
        }
        return compiled;
    }

    // Set up the procedural rules we got, and return the CSS for them.
    function compile_procedural(rules) {
        const css = [`[${marker}] ${hide_declaration}`];
        procedural = rules.map((rule, index) => compile_rule(rule, index, css))
            .filter((rule) => rule !== null);
        return css;
    }

    function on_mutations(mutations) {
        schedule_procedural();
        if (!generic) {
            return;
        }
        for (const mutation of mutations) {
            if (mutation.type === "attributes") {
                collect_element(mutation.target);
            } else {
                for (const node of mutation.addedNodes) {
                    collect_tree(node);
                }
            }
        }
        if (batch_timer === null && (new_classes.length || new_ids.length)) {
            batch_timer = setTimeout(ask_about_new, batch_delay);
        }
    }

    function stop_observing() {
        if (observer !== null) {
            observer.disconnect();
            observer = null;
        }
        if (procedural_timer !== null) {
            clearTimeout(procedural_timer);
            procedural_timer = null;
        }
        if (adopt_timer !== null) {
            clearInterval(adopt_timer);
            adopt_timer = null;
        }
    }

    function apply(rules) {
        stop_observing();
        if (sheet === null) {
            sheet = new CSSStyleSheet();
        } else {
            sheet.replaceSync("");
        }
        seen_classes = new Set();
        seen_ids = new Set();
        new_classes = [];
        new_ids = [];
        unmark_all();
        procedural = [];
        procedural_pending = false;
        generic = false;

        if (!rules.enabled) {
            return;
        }
        generic = rules.generic;

        const css = rules.hide.map(
            (selector) => `${selector} ${hide_declaration}`);
        if (rules.procedural.length) {
            css.push(...compile_procedural(rules.procedural));
        }
        add_rules(css);
        adopt_timer = setInterval(adopt_sheet, adopt_interval);

        if (generic || procedural.length) {
            observer = new MutationObserver(on_mutations);
            observer.observe(document, {
                "subtree": true,
                "childList": true,
                "attributes": true,
                "attributeFilter": ["class", "id"],
            });
        }
        if (generic && document.documentElement) {
            collect_tree(document.documentElement);
            ask_about_new();
        }
        schedule_procedural(0);
    }

    function load_rules(tries = max_tries) {
        const url = window.location.href;
        last_url = url;
        bridge.rules(token, url, (json) => {
            const answer = JSON.parse(json);
            if (answer.token !== token) {
                if (tries > 1) {
                    load_rules(tries - 1);
                }
            } else if (url === last_url) {
                apply(answer);
            }
        });
    }

    // Called when the URL changed without a new document being created.
    funcs.refresh = () => {
        if (bridge !== null && window.location.href !== last_url) {
            load_rules();
        }
    };

    function ask_as_frame(what, query, callback) {
        fetch(`${frame_url}${what}${query}`)
            .then((response) => response.json())
            .then((answer) => callback(JSON.stringify({...answer, token})))
            .catch(() => {
                // Hiding elements is disabled for the page.
            });
    }

    // What the channel gives us in the main frame.
    const frame_bridge = {
        "rules": (_token, _url, callback) => {
            ask_as_frame("cosmetic", "", callback);
        },
        "generic_selectors": (request, callback) => {
            const {classes, ids} = JSON.parse(request);
            const names = [
                ...classes.map((name) => ["classes", name]),
                ...ids.map((name) => ["ids", name]),
            ];
            for (let i = 0; i < names.length; i += frame_batch_size) {
                const batch = {"classes": [], "ids": []};
                const part = names.slice(i, i + frame_batch_size);
                for (const [kind, name] of part) {
                    batch[kind].push(name);
                }
                ask_as_frame(
                    "generic",
                    `?${encodeURIComponent(JSON.stringify(batch))}`,
                    callback);
            }
        },
    };

    // The transport is only available in the main frame.
    if (window.top !== window) {
        bridge = frame_bridge;
        load_rules();
    } else if (window.qt && window.qt.webChannelTransport) {
        // eslint-disable-next-line no-undef
        const web_channel = new QWebChannel(
            window.qt.webChannelTransport, (channel) => {
                bridge = channel.objects.cosmetic;
                load_rules();
            });
        // An answer for a request of the previous document, which we didn't
        // make. QWebChannel would fail on that.
        const handle_response = web_channel.handleResponse;
        web_channel.handleResponse = (message) => {
            if (web_channel.execCallbacks[message.id]) {
                handle_response(message);
            }
        };
    }

    return funcs;
})();
