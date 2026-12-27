const net = require('node:net')
const listen = net.Server.prototype.listen
net.Server.prototype.listen = function (...a) {
  if (typeof a[0] === 'number' && (a.length === 1 || typeof a[1] === 'function' || a[1] === undefined))
    a.splice(1, 0, '127.0.0.1')
  else if (a[0] && typeof a[0] === 'object' && 'port' in a[0] && !a[0].host) a[0].host = '127.0.0.1'
  return listen.apply(this, a)
}
const connect = net.Socket.prototype.connect
net.Socket.prototype.connect = function (...args) {
  const a = Array.isArray(args[0]) ? args[0] : args
  const host = typeof a[0] === 'object' ? a[0].host : typeof a[1] === 'string' ? a[1] : null
  if (host && !['127.0.0.1', 'localhost', '::1'].includes(host)) throw Error('offline')
  return connect.apply(this, args)
}
