// One callback clock for both applications. Keep paths without queries, no payloads.
;(() => {
  const q = (css) => document.querySelector(css)
  const measure = (window.trial = { pending: 0, outside: 0, calls: [], errors: 0, ready: 0, initial: 0 })
  const send = window.fetch.bind(window)
  window.fetch = async (input, init) => {
    const u = new URL(input.url || input, location.href)
    if (u.origin === 'https://api.realworld.motora-dev.com' && u.pathname.startsWith('/api/')) {
      const path = location.origin + u.pathname + u.search
      input = input instanceof Request ? new Request(path, input) : path
    } else if (u.origin !== location.origin) {
      measure.outside++
      throw Error('Only the local origin is available')
    }
    const record = {
      path: u.pathname,
      start: performance.now(),
      method: init?.method || input.method || 'GET',
      status: 0,
    }
    measure.calls.push(record)
    measure.pending++
    try {
      const response = await send(input, init)
      record.status = response.status
      record.headers = performance.now()
      return response
    } finally {
      measure.pending--
    }
  }
  addEventListener('error', () => measure.errors++)
  addEventListener('unhandledrejection', () => measure.errors++)
  const row = 'app-article-list h2,.catalog .article-link'
  const title = 'app-article h1,.reader h1'
  const button = 'app-article-meta button,.reader .favorite-toggle'
  const selected = (window.selected = () => /Unfavorite|お気に入り解除/.test(q(button)?.textContent || ''))
  const list = () =>
    [...document.querySelectorAll(row)].map((x) => x.textContent.trim()).join('|') ===
      'First|Entry 2|Entry 3|Entry 4|Entry 5|Entry 6|Entry 7|Entry 8' &&
    q('app-tag-list,.feed aside')?.textContent.includes('日本語')
  const detail = () =>
    q(title)?.textContent.trim() === 'First' &&
    q('.prose strong,.reader .markdown strong')?.textContent === 'detail' &&
    q('app-article-comment p,.comment .body')?.textContent.trim() === 'sample comment'
  const owner = () =>
    document.body?.innerText.includes('local_writer') && q('app-comment-form,#comment') && q(button)
  const target = location.pathname.endsWith('/first') ? () => detail() && owner() : list
  const connected = () => q('#app')?.dataset.start === 'attached' || q('app-root')?.hasAttribute('ng-version')
  let frames = 0
  function sample() {
    const checked = measure.calls.some((x) => x.path === '/api/auth/check-session' && x.status === 200)
    if (
      document.readyState === 'complete' &&
      checked &&
      connected() &&
      !measure.pending &&
      target() &&
      !q('#busy') &&
      performance.getEntriesByName('first-contentful-paint').length
    ) {
      if (++frames === 2) {
        measure.ready = performance.now()
        measure.attached = q('#app')?.dataset.start || 'ng-version'
        measure.reused = original === q(location.pathname.endsWith('/first') ? title : row)
        return
      }
    } else frames = 0
    requestAnimationFrame(sample)
  }
  let original
  const observe = new MutationObserver(() => {
    const element = q(location.pathname.endsWith('/first') ? title : row)
    if (element) {
      original = element
      measure.initial = performance.now()
      observe.disconnect()
    }
  })
  observe.observe(document, { childList: true, subtree: true })
  requestAnimationFrame(sample)
  const actions = {
    open: [() => q(row).click(), detail],
    back: [() => history.back(), list],
    add: [
      () => q(button).click(),
      () => selected() && measure.calls.some((x) => x.method === 'POST' && x.status === 200),
    ],
  }
  window.perform = (name) =>
    new Promise((resolve) => {
      const [action, done] = actions[name]
      let start, deadline
      const observer = new MutationObserver(() => {
        if (!done()) return
        const elapsed = performance.now() - start
        observer.disconnect()
        clearTimeout(deadline)
        resolve(elapsed)
      })
      observer.observe(document.body, {
        attributes: true,
        characterData: true,
        childList: true,
        subtree: true,
      })
      start = performance.now()
      action()
      deadline = setTimeout(() => {
        observer.disconnect()
        resolve(null)
      }, 4000)
    })
})()
