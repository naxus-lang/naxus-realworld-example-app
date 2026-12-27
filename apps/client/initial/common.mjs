// This file and exactly one of render.mjs / connect.mjs share the checked
// module's lexical scope. Only the final call to main is supplied by the host.
const rwRoute = () => rwRoutes[nxMatch(location.pathname).index ?? rwRoutes.length - 1]
const rwSession = "/api/auth/check-session"
const rwDigest = async value => {
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(JSON.stringify(value)))
  return Array.from(new Uint8Array(bytes), x => x.toString(16).padStart(2, "0")).join("")
}

// Let every completion run its Naxus callback, dispatch, flush, and create
// any children before the next completion. The same order gives stable
// creation numbers even for transient branches and nested @for regions.
async function rwStart(load) {
  const pending = []
  let session
  fetch = (url, options) => new Promise((resolve, reject) => {
    if (options.method !== "GET") throw Error("Unexpected initial mutation")
    if (url === rwSession) {
      session = () => globalThis.fetch(url, options).then(resolve, reject)
    } else pending.push({url, resolve})
  })
  main()
  const tick = () => new Promise(resolve => {
    const {port1, port2} = new MessageChannel()
    port1.onmessage = () => { port1.close(); port2.close(); resolve() }
    port2.postMessage(0)
  })
  await tick()
  while (pending.length) {
    const {url, resolve} = pending.shift()
    const [status, body] = await load(url)
    resolve({status, headers: new Headers({"content-type": "application/json"}), text: () => body})
    await tick()
  }
  return session
}
