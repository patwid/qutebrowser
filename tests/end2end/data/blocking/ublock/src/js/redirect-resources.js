export default new Map([
    [ '1x1.gif', {
        alias: '1x1-transparent.gif',
        data: 'blob',
    } ],
    [ 'click2load.html', {
        params: [ 'aliasURL', 'url' ],
    } ],
    [ 'googletagservices_gpt.js', {
        alias: [ 'googletagservices.com/gpt.js', 'googletagservices-gpt' ],
        data: 'text',
    } ],
    [ 'noop.json', {
        alias: [ 'noopjson' ],
        data: 'text',
    } ],
    // A scriptlet at the same time
    [ 'set-constant.js', {
    } ],
    [ 'unknown.type', {
    } ],
]);
