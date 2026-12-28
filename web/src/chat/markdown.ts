import MarkdownIt from 'markdown-it'
import DOMPurify from 'dompurify'
import hljs from 'highlight.js/lib/core'
import python from 'highlight.js/lib/languages/python'
import javascript from 'highlight.js/lib/languages/javascript'
import typescript from 'highlight.js/lib/languages/typescript'
import bash from 'highlight.js/lib/languages/bash'
import json from 'highlight.js/lib/languages/json'
import sql from 'highlight.js/lib/languages/sql'
import css from 'highlight.js/lib/languages/css'
import xml from 'highlight.js/lib/languages/xml'
import diff from 'highlight.js/lib/languages/diff'

for (const [lang, fn] of Object.entries({ python, javascript, typescript, bash, json, sql, css, xml, diff }))
  hljs.registerLanguage(lang, fn)
const md = new MarkdownIt({
  html: false,
  breaks: true,
  highlight(code, lang) {
    if (code.length > 30000 || !hljs.getLanguage(lang)) return ''
    return hljs.highlight(code, { language: lang, ignoreIllegals: true }).value
  },
}).disable('image')
md.validateLink = (url) => /^https?:\/\//i.test(url)
md.renderer.rules.link_open = (tokens, i, opts, _env, self) => {
  tokens[i].attrSet('target', '_blank')
  tokens[i].attrSet('rel', 'noreferrer noopener')
  return self.renderToken(tokens, i, opts)
}
// Returning to an immutable message can reuse the sanitized, highlighted HTML.
// Weak keys let the browser reclaim it along with the transcript.
type MarkdownSource = { content: string }
const rendered = new WeakMap<MarkdownSource, string>()
export function markdown(message: MarkdownSource) {
  const cached = rendered.get(message)
  if (cached !== undefined) return cached
  const html = DOMPurify.sanitize(md.render(message.content), {
    ALLOWED_TAGS: [
      'a',
      'p',
      'strong',
      'em',
      's',
      'code',
      'pre',
      'span',
      'br',
      'blockquote',
      'ul',
      'ol',
      'li',
      'table',
      'thead',
      'tbody',
      'th',
      'td',
      'tr',
      'hr',
      'h1',
      'h2',
      'h3',
      'h4',
      'h5',
      'h6',
    ],
    ALLOWED_ATTR: ['href', 'rel', 'target', 'class', 'start', 'title'],
    ALLOW_DATA_ATTR: false,
  })
  rendered.set(message, html)
  return html
}
