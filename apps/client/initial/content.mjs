
function rwEscape(value) {
  return String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#39;").replaceAll("\r", "&#13;")
}

function rwPath(lang, path = location.pathname) {
  return "/" + lang + path.slice(3)
}

// Only carry public filters across the server-rendered links and sign-in.
// The live language selector can also preserve opaque browser-only parameters.
function rwPublicQuery() {
  const query = new URLSearchParams()
  for (const [key,value] of new URLSearchParams(location.search))
    if (["type","tab","tag","author","favorited","offset","limit","from"].includes(key)) query.append(key,value)
  return query.size ? "?" + query : ""
}

// Only public fields that the reader has actually displayed are eligible.
function rwMetadata(route, title, summary, tags, error) {
  const ja = rwLang === "ja"
  const names = {
    HomeRoute: ja ? "ホーム" : "Home",
    ArticleRoute: ja ? "記事" : "Article",
    ProfileRoute: ja ? "プロフィール" : "Profile",
    PrivacyRoute: ja ? "プライバシーポリシー" : "Privacy policy",
    EditorRoute: ja ? "記事作成" : "New article",
    UpdateRoute: ja ? "記事編集" : "Edit article",
    ManageRoute: ja ? "記事の更新・削除" : "Manage articles",
    LoginRoute: ja ? "ログイン" : "Sign in",
    RegisterRoute: ja ? "新規登録" : "Sign up",
    SettingsRoute: ja ? "設定" : "Settings"
  }
  const publicPage = ["HomeRoute","ArticleRoute","ProfileRoute","PrivacyRoute"].includes(route)
  const missing = !names[route] || (publicPage && !!error)
  const heading = missing ? error || (ja ? "ページが見つかりません" : "Page unavailable")
    : title || names[route]
  const description = missing ? heading : summary || (route === "PrivacyRoute"
    ? (ja ? "保存内容とアクセス解析の設定について" : "Data storage and analytics preferences")
    : (ja ? "記事を投稿して知識を共有できる場所です。" : "A place to write articles and share knowledge."))
  const canonical = location.origin + location.pathname.replace(/\/$/, "")
  const query = new URLSearchParams({title: Array.from(heading).slice(0,120).join("")})
  if (tags) query.set("tags", Array.from(tags.split(" #").slice(1,4).join(",")).slice(0,96).join(""))
  const image = location.origin + "/og?" + query
  const meta = {
    description, "og:title": heading, "og:description": description, "og:site_name": "conduit",
    "og:type": route === "ArticleRoute" && title && !missing ? "article" : "website",
    "og:locale": ja ? "ja_JP" : "en_US", "og:url": canonical, "og:image": image,
    "og:image:width": "1200", "og:image:height": "630", "og:image:alt": heading,
    "twitter:card": "summary_large_image", "twitter:title": heading,
    "twitter:description": description, "twitter:image": image
  }
  const head = [["title", {}, heading + " | conduit"]]
  for (const [key, content] of Object.entries(meta))
    head.push(["meta", {[key.startsWith("og:") ? "property" : "name"]: key, content}])
  if (publicPage && !missing) {
    head.push(["link", {rel:"canonical", href:canonical}])
    for (const lang of ["en","ja"]) head.push(["link", {rel:"alternate", hreflang:lang,
      href: location.origin + rwPath(lang).replace(/\/$/, "")}])
  } else head.push(["meta", {name:"robots", content:"noindex"}])
  return head
}
