// Request-local writer for the subset of DOM operations used during the
// initial anonymous render. It never evaluates template text or handles events.
import {readFileSync} from "node:fs"
const [target, port, origin] = JSON.parse(readFileSync(0, "utf8"))
const location = new URL(origin + target)
const window = new EventTarget()
let nextId = 0
const escape = rwEscape
class Part {
  constructor(type, name, data) {
    this.nodeType = type
    this.localName = name
    this.data = data
    this.attrs = new Map()
    this.childNodes = []
    if (type === 1 || type === 3 || type === 8) this.id = ++nextId
  }
  get firstChild() { return this.childNodes[0] }
  get lastChild() { return this.childNodes.at(-1) }
  get nextSibling() { return this.parentNode?.childNodes[this.parentNode.childNodes.indexOf(this) + 1] }
  setAttribute(k, v) { this.attrs.set(k, String(v)) }
  set href(v) { this.setAttribute("href", v) }
  set tabIndex(v) { this.setAttribute("tabindex", v) }
  addEventListener() {}
  removeEventListener() {}
  appendChild(node) { this.append(node); return node }
  append(node) {
    if (typeof node === "string") {
      if (this.lastChild?.nodeType === 0) { this.lastChild.data += node; return }
      node = new Part(0, "", node)
    }
    node.parentNode = this
    this.childNodes.push(node)
  }
  prepend(node) { node.parentNode = this; this.childNodes.unshift(node) }
  before(fragment) {
    const siblings = this.parentNode.childNodes
    for (const node of fragment.childNodes) node.parentNode = this.parentNode
    siblings.splice(siblings.indexOf(this), 0, ...fragment.childNodes.splice(0))
  }
  remove() {
    const nodes = this.parentNode.childNodes
    nodes.splice(nodes.indexOf(this), 1)
    this.parentNode = null
  }
  replaceChildren() { this.childNodes.length = 0 }
}

const root = new Part(1, "app-root")
const document = {
  querySelectorAll: tag => tag === "app-root" ? [root] : [],
  createElement: tag => new Part(1, tag),
  createComment: () => new Part(8),
  createTextNode: data => new Part(3, "", data),
  createDocumentFragment: () => new Part(11)
}
const order = [], layout = []
function write(node) {
  if (node.nodeType === 0) { layout.push(node.data); return escape(node.data) }
  order.push(node.id)
  if (node.nodeType === 8) { layout.push(8); return "<!---->" }
  if (node.nodeType === 3) {
    layout.push([3, String(node.data)])
    return "<!--rw-->" + escape(node.data) + "<!--/rw-->"
  }
  const tag = node.localName
  if (tag === "input") node.setAttribute("value", node.value ?? "")
  layout.push([tag, [...node.attrs]])
  const attrs = [...node.attrs].map(([key,value]) => ' ' + key + '="' + escape(value) + '"').join("")
  let children
  if (node.attrs.get("class") === "body markdown") {
    const tree = rwMarkdown(textOf(find(root, "markdown-source")))
    layout.push(["markdown", tree])
    children = rwMarkdownHTML(tree)
  } else children = node.childNodes.map(write).join("")
  layout.push(null)
  return "<" + tag + attrs + ">" + (tag === "input" ? "" : children + "</" + tag + ">")
}

function publicBody(path, body) {
  const type = path === "/api/tags" ? "tags" : path === "/api/articles" ? "articles" :
    path.startsWith("/api/profiles/") ? "profile" : path.split("/").length === 5 ? "comments" : "article"
  if (nxJsonStrict(body, ...rwSchemas[type]).error) return "{}"
  // Never transfer a viewer projection, even if an upstream implementation
  // changes its default. Keep the original wire integers for the Naxus reader.
  let anonymous = true
  JSON.parse(body, (key, value) => {
    if ((key === "favorited" || key === "following") && value !== false) anonymous = false
    return value
  })
  return anonymous ? body : "{}"
}

const reads = [], data = []
async function load(url) {
  const path = url.split("?")[0]
  if (data.length >= 3 || !/^\/api\/(?:tags|articles(?:\/[^/]+(?:\/comments)?)?|profiles\/[^/]+)$/.test(path))
    throw Error("Non-public read")
  let status = 401, body = "{}"
  // A private feed never crosses the SSR boundary.
  if (path !== "/api/articles/feed") {
    const reply = await globalThis.fetch("http://127.0.0.1:" + port + url, {
      redirect: "error", credentials: "omit", signal: AbortSignal.timeout(5000)
    })
    reads.push(path)
    status = reply.status
    if (status === 200 && reply.headers.get("content-type")?.split(";")[0] === "application/json") {
      body = await reply.text()
      if (body.length > 4_194_304) throw Error("Too much data")
      body = publicBody(path, body)
    }
  }
  data.push([url, status, body])
  return [status, body]
}

function textOf(part) {
  if (!part) return ""
  return part.data ?? part.childNodes.map(textOf).join("")
}
function find(part, name) {
  if (!part) return
  if (part.attrs.get("class") === name || part.localName === name) return part
  for (const child of part.childNodes) {
    const result = find(child, name)
    if (result) return result
  }
}
function metadata(route) {
  const reader = find(root, "reader")
  return rwMetadata(route, textOf(find(reader, "h1")),
    textOf(find(reader, route === "ProfileRoute" ? "body" : "summary")),
    textOf(find(reader, "tags")), textOf(find(find(root, "error"), "h1")))
    .map(([name, attrs, value]) => "<" + name + " data-rw" +
      Object.entries(attrs).map(([k,v]) => " " + k + '="' + escape(v) + '"').join("") +
      ">" + (value ? escape(value) + "</title>" : "")).join("\n")
}
const [route, version] = rwRoute()
if (version) {
  await rwStart(load)
  for (const link of find(root, "languages").childNodes) {
    const lang = link.attrs.get("id").slice(-2)
    link.href = rwPath(lang) + rwPublicQuery()
    link.setAttribute("lang", lang)
    link.setAttribute("hreflang", lang)
    if (lang === rwLang) link.setAttribute("aria-current", "page")
  }
  const body = root.childNodes.map(write).join("")
  const address = await rwDigest([location.pathname, location.search])
  const state = [route, version, rwBuild, address, order, rwLang, data]
  const sum = await rwDigest([state, layout])
  const seed = '<template id="rw-seed" data-route="' + route + '" data-version="' + version +
    '" data-check="' + sum + '" data-state="' + escape(JSON.stringify(state)) + '"></template>'
  const html = '<app-root id="app" data-initial="">' + body + '</app-root>' + seed
  process.stdout.write(JSON.stringify({reads, html, head:metadata(route)}))
} else process.stdout.write(JSON.stringify({html:null, head:metadata(route)}))
// No cross-request timers or session delivery. Flush stdout before exiting.
process.stdout.end(() => process.exit(0))
