// Test-only loopback bindings. Never print URLs, headers, session data or config.
require('./local.cjs')
const http = require('node:http')
const listen = http.Server.prototype.listen
http.Server.prototype.listen = function (...args) {
  return listen.call(this, 0, '127.0.0.1', () => {
    process.stdout.write('private-ready ' + this.address().port + '\n')
    if (typeof args.at(-1) === 'function') args.at(-1)()
  })
}
const send = globalThis.fetch
globalThis.fetch = (req, opt) => {
  const url = new URL(req.url || req)
  if (
    !process.env.LOCAL_API ||
    url.origin !== 'https://api.realworld.motora-dev.com' ||
    !url.pathname.startsWith('/api/')
  )
    throw Error('offline')
  process.stdout.write('private-read ' + url.pathname + '\n')
  return send('http://127.0.0.1:' + process.env.LOCAL_API + url.pathname + url.search, {
    method: req.method,
    headers: req.headers,
    ...opt,
    redirect: 'error',
  })
}
