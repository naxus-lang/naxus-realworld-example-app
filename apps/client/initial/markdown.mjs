// Marked supplies tokens only. Never parse article HTML or assign innerHTML.
// Output is a small tree of fixed tags with at most one user-provided attribute.
import {lexer} from "./marked.mjs"

function rwMarkdown(source) {
  const plain = value => String(value).replaceAll("\u0000", "\uFFFD")
  if (source.length > 131072) return [plain(source)]
  let remaining = 10000
  function children(tokens, depth = 0, inLink = false) {
    if (depth > 24) throw Error("Too deep")
    return tokens.map(token => {
      if (--remaining < 0) throw Error("Too long")
      const nested = () => children(token.tokens || [], depth + 1, inLink)
      switch (token.type) {
        case "space": return ""
        case "heading": return ["h" + Math.min(6, token.depth + 1), nested()]
        case "paragraph": return ["p", nested()]
        case "strong": case "em": case "del": case "blockquote": return [token.type, nested()]
        case "list": return [token.ordered ? "ol" : "ul", children(token.items, depth + 1)]
        case "list_item": return ["li", nested()]
        case "code": return ["pre", [["code", [plain(token.text)]]]]
        case "codespan": return ["code", [plain(token.text)]]
        case "br": case "hr": return [token.type, []]
        case "link": {
          const href = token.href
          if (!inLink && /^(?:https?:\/\/|\/(?!\/))/i.test(href) && !/[\\\s\x00-\x1f\x7f]/.test(href)) {
            try {
              const url = new URL(href, location.origin)
              if (!url.username && !url.password)
                return ["a", children(token.tokens, depth + 1, true), url.href]
            } catch { /* display the label only */ }
          }
          return ["span", nested()]
        }
        case "image": return plain(token.text)
        case "text": return token.tokens ? ["span", nested()] : plain(token.text)
        case "escape": return plain(token.text)
        default: return plain(token.raw)
      }
    }).filter(Boolean)
  }
  try { return children(lexer(source)) } catch { return [plain(source)] }
}

function rwMarkdownHTML(tree) {
  return tree.map(node => {
    if (typeof node === "string") return rwEscape(node)
    const [tag, body, href] = node
    const start = "<" + tag + (href ? ' href="' + rwEscape(href) + '" rel="noreferrer nofollow ugc"' : "") + ">"
    return ["br", "hr"].includes(tag) ? start : start + rwMarkdownHTML(body) + "</" + tag + ">"
  }).join("")
}
