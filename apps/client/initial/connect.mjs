// Bind compiled DOM operations to the already parsed nodes for one mount.
// No prototype changes. Later mounts and requests go to the browser directly.
const browser = globalThis.document
const send = (...args) => globalThis.fetch(...args)
let document = browser, fetch = send

async function inspectPage(root, seed) {
  const [route, version] = rwRoute()
  if (!version || seed?.localName !== "template" || seed.dataset.route !== route ||
      seed.dataset.version !== version || !root.hasAttribute("data-initial")) return
  const state = JSON.parse(seed.dataset.state)
  const [name, stamp, build, address, order, lang, data] = state
  if (lang !== rwLang || browser.documentElement.lang !== rwLang || name !== route || stamp !== version || build !== rwBuild ||
      address !== await rwDigest([location.pathname, location.search])) return
  const layout = [], claims = new Map()
  let index = 0
  function remember(node) {
    const id = order[index++]
    if (!Number.isSafeInteger(id) || id <= 1 || claims.has(id)) throw Error("Invalid node")
    claims.set(id, node)
  }
  function scan(parent) {
    for (let node = parent.firstChild; node; node = node.nextSibling) {
      if (node.nodeType === 1) {
        remember(node)
        layout.push([node.localName, [...node.attributes].map(a => [a.name, a.value])])
        if (node.matches(".reader .body.markdown")) {
          const text = node.parentNode.querySelector(".markdown-source").textContent
          const tree = rwMarkdown(text)
          const copy = node.cloneNode(false)
          draw(copy, tree)
          if (!node.isEqualNode(copy)) throw Error("Markdown mismatch")
          rendered.set(node, text)
          layout.push(["markdown", tree])
        } else scan(node)
        layout.push(null)
      } else if (node.nodeType === 3) layout.push(node.data)
      else if (node.nodeType === 8 && node.data === "") {
        remember(node)
        layout.push(8)
      } else if (node.nodeType === 8 && node.data === "rw") {
        const text = node.nextSibling?.nodeType === 3 ? node.nextSibling :
          parent.insertBefore(browser.createTextNode(""), node.nextSibling)
        remember(text)
        layout.push([3, text.data])
        node = text.nextSibling
        if (node?.nodeType !== 8 || node.data !== "/rw") throw Error("Missing text boundary")
      } else throw Error("Unexpected node")
    }
  }
  scan(root)
  if (index !== order.length || seed.dataset.check !== await rwDigest([state, layout])) return
  return {claims, data}
}

// During initial creation @if and @for construct a range in a fragment.
// Count the existing nodes without moving them (moving an input breaks IME).
class RangeDraft {
  childNodes = []
  get firstChild() { return this.childNodes[0] }
  get lastChild() { return this.childNodes.at(-1) }
  appendChild(n) { this.childNodes.push(n); return n }
  append(n) { this.childNodes.push(typeof n === "string" ? browser.createTextNode(n) : n) }
  prepend(n) { this.childNodes.unshift(n) }
  replaceChildren() { this.childNodes.length = 0 }
}

async function attachPage(root, {claims, data}) {
  const undo = []
  function temporary(node, name, descriptor) {
    Object.defineProperty(node, name, {configurable: true, ...descriptor})
    undo.push(() => { delete node[name] })
  }
  function adopt(node) {
    // All static content has already been checked. Discard insertions of
    // placeholders and transient loading branches while replaying reads.
    if (node.nodeType === 1) {
      temporary(node, "append", {value() {}})
      temporary(node, "appendChild", {value: child => child})
      temporary(node, "replaceChildren", {value() {}})
      if (node.localName === "input")
        temporary(node, "value", {get: Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").get, set() {}})
    }
    if (node.nodeType === 8) temporary(node, "before", {value() {}})
    return node
  }
  let sequence = 1, cursor = 0
  function take(type, tag, create) {
    const node = claims.get(++sequence)
    if (!node) return create()
    if (node.nodeType !== type || (tag && node.localName !== tag)) throw Error("Wrong node")
    claims.delete(sequence)
    return adopt(node)
  }
  try {
    document = {
      getElementById: id => id === "app" ? adopt(root) : null,
      createElement: tag => take(1, tag, () => browser.createElement(tag)),
      createComment: () => take(8, null, () => browser.createComment("")),
      createTextNode: value => take(3, null, () => browser.createTextNode(value)),
      createDocumentFragment: () => new RangeDraft()
    }
    const resume = await rwStart(url => {
      const [key, status, body] = data[cursor++]
      if (key !== url) throw Error("Wrong initial resource")
      return [status, body]
    })
    if (claims.size || cursor !== data.length || !resume) throw Error("Incomplete attachment")
    return resume
  } finally {
    document = browser
    fetch = send
    for (const release of undo) release()
  }
}

function edits(root) {
  if (rwRoute()[0] !== "HomeRoute") return []
  const saved = []
  for (const id of ["tag", "author", "favorited", "offset", "limit"]) {
    const fields = root.querySelectorAll(".catalog .filters input#" + id)
    if (fields.length !== 1 || fields[0].type !== "text") continue
    const field = fields[0]
    const focused = browser.activeElement === field
    const composing = root.composing === field
    if (focused || field.value !== field.defaultValue || composing)
      saved.push({id, field, focused, composing, value: field.value, start: field.selectionStart,
                  end: field.selectionEnd, direction: field.selectionDirection})
  }
  return saved
}

function restore(root, saved) {
  for (const edit of saved) {
    const field = root.querySelector(".filters input#" + edit.id)
    if (!field) continue
    if (field !== edit.field) {
      field.value = edit.value
      if (edit.focused) {
        field.focus({preventScroll: true})
        field.setSelectionRange(edit.start, edit.end, edit.direction)
      }
    }
    if (field === edit.field && root.composing === field) {
      // Give the binding the value *before* composition. The OS may
      // commit the same characters that were visible during attachment.
      const original = root.beforeComposition
      Object.defineProperty(field, "value", {configurable: true, get: () => original})
      try {
        field.dispatchEvent(new Event("input"))
        field.dispatchEvent(new CompositionEvent("compositionstart"))
      } finally { delete field.value }
    } else field.dispatchEvent(new Event("input", {bubbles: true}))
  }
}

async function startPage() {
  const root = browser.getElementById("app")
  const seed = browser.getElementById("rw-seed")
  const url = location.pathname + location.search
  let page, resume
  try { page = await inspectPage(root, seed) } catch { /* corrupt markup */ }
  seed?.remove()
  if (url !== location.pathname + location.search) page = null
  let saved = edits(root)
  if (page) {
    try {
      resume = await attachPage(root, page)
      if (url !== location.pathname + location.search) throw Error("Navigation during attachment")
      saved = edits(root)
    } catch {
      resume = null
      nxDestroy(nxRoots.get("app"))
      nxRoots.delete("app")
    }
  }
  if (!resume) main()
  root.dataset.start = resume ? "attached" : rwRoute()[1] ? "recovered" : "client"
  root.removeAttribute("data-initial")
  restore(root, saved)
  if (resume) {
    root.querySelector("#public-view").click()
    resume()
  }
}

const rendered = new WeakMap()
function draw(parent, tree) {
  for (const node of tree) {
    if (typeof node === "string") parent.append(node)
    else {
      const [tag, body, href] = node
      const element = browser.createElement(tag)
      if (href) {
        element.href = href
        element.rel = "noreferrer nofollow ugc"
      }
      draw(element, body)
      parent.appendChild(element)
    }
  }
  parent.normalize()
}

function watchContent() {
  const root = browser.getElementById("app")
  const read = selector => root.querySelector(selector)?.textContent || ""
  let lastHead, lastPage
  function refresh() {
    const [name] = rwRoute()
    const body = root.querySelector(".reader .body.markdown")
    if (body) {
      const text = read(".reader .markdown-source")
      if (rendered.get(body) !== text) {
        rendered.set(body, text)
        body.replaceChildren()
        draw(body, rwMarkdown(text))
      }
    }
    const head = rwMetadata(name, read(".reader h1"), read(name === "ProfileRoute" ?
      ".reader .body" : ".reader .summary"), read(".reader .tags"), read(".error h1"))
    const key = JSON.stringify(head)
    if (lastHead !== key) {
      lastHead = key
      for (const node of browser.head.querySelectorAll("[data-rw],title")) node.remove()
      for (const [tag, attrs, value] of head) {
        const node = browser.createElement(tag)
        node.dataset.rw = ""
        for (const [k,v] of Object.entries(attrs)) node.setAttribute(k,v)
        if (value) node.textContent = value
        browser.head.append(node)
      }
    }
    for (const lang of ["en","ja"]) {
      const link = root.querySelector("#lang-" + lang)
      link.href = rwPath(lang) + location.search + location.hash
      link.lang = link.hreflang = lang
      if (lang === rwLang) link.setAttribute("aria-current", "page")
    }
    if (lastPage !== location.pathname) {
      lastPage = location.pathname
      countPage()
    }
  }
  new MutationObserver(refresh).observe(root, {childList:true, characterData:true, subtree:true})
  window.addEventListener("popstate", refresh)
  window.addEventListener("hashchange", refresh)
  window.addEventListener("rw-query", refresh)
  refresh()
}

// Only remember first-party screen paths and recognized list parameters.
// Consume the intent once, on the callback landing page, never on a normal visit.
function rememberReturn() {
  let from
  browser.addEventListener("click", event => {
    const link = event.target.closest("a")
    if (!link || link.origin !== location.origin || event.button || event.ctrlKey || event.metaKey || event.shiftKey) return
    if (link.pathname === "/" + rwLang + "/login" && rwRoute()[0] !== "LoginRoute") {
      from = location.pathname.replace(/\/$/, "") + rwPublicQuery()
    }
    if (link.pathname === "/api/auth/login/google") {
      try {
        sessionStorage.setItem("rw.return", JSON.stringify({
          lang: rwLang, path: from || "/" + rwLang, time: Date.now()
        }))
      } catch { /* storage denied, use the browser language */ }
    }
  }, true)
}

const consentKey = "cookie-consent"
let permission
function consent() {
  try {
    const value = localStorage.getItem(consentKey)
    if (value === "accepted" || value === "rejected") return value
  } catch { /* deny on storage failure */ }
  return null
}
function countPage() {
  if (permission !== "accepted" || consent() !== "accepted") return
  const route = rwRoute()[0]
  // Never send the address, query, slug, account or cookies.
  send("/_analytics", {method:"POST", credentials:"omit", referrerPolicy:"no-referrer",
    redirect:"error", body:rwLang + " " + route}).catch(() => {})
}
function installConsent() {
  const prompt = browser.getElementById("consent")
  const error = browser.getElementById("storage-error")
  function sync() {
    permission = consent()
    prompt.hidden = !!permission
    error.hidden = true
  }
  sync()
  window.addEventListener("storage", event => { if (!event.key || event.key === consentKey) sync() })
  window.addEventListener("pageshow", event => { if (event.persisted) sync() })
  browser.addEventListener("click", event => {
    const id = event.target.id
    if (!["accept","reject","reset-consent"].includes(id)) return
    permission = null
    try {
      if (id === "reset-consent") localStorage.removeItem(consentKey)
      else localStorage.setItem(consentKey, id === "accept" ? "accepted" : "rejected")
      sync()
      if (id === "accept") countPage()
      if (id === "reset-consent") browser.getElementById("reject").focus()
    } catch {
      prompt.hidden = false
      error.hidden = false
    }
  })
}

const expected = /^\/(en|ja)(?:\/|$)/.exec(location.pathname)?.[1]
if (expected !== rwLang) {
  // One fresh request for the correct language, even with a mixed HTML/JS pair.
  if (!expected || new URL(import.meta.url).search) throw Error("Language unavailable")
  await import("/" + expected + "/main.mjs?restore")
} else {
  await startPage()
  browser.documentElement.lang = rwLang
  rememberReturn()
  installConsent()
  watchContent()
}
