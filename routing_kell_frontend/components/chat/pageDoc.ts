/**
 * A bare fragment (an svg, a div) is wrapped so it has a page to sit in; a whole page is used as it is.
 *
 * Either way a tiny script is put first, so a script error inside the sandboxed frame reaches the viewer as a message
 * (`{ type: "kell:canvas-error", message, line }`) and the person is told, without the page being touched. It only reports:
 * the frame keeps `sandbox="allow-scripts allow-downloads allow-forms"`, never `allow-same-origin`.
 *
 * It also carries arrow keys in: when the person's focus is on the viewer around the frame rather than inside it, the viewer posts
 * `{ type: "kell:key", key }` and the page gets a real keydown/keyup (so a slide deck's own arrow handlers run), and a page that
 * does not handle the key is scrolled. Only messages from the parent window are believed.
 */
export const ERROR_SHIM = `<script>(function(){function r(m,l){try{parent.postMessage({type:"kell:canvas-error",message:String(m||"Script error").slice(0,300),line:l||0},"*")}catch(e){}}window.addEventListener("error",function(e){r(e&&e.message,e&&e.lineno)});window.addEventListener("unhandledrejection",function(e){var x=e&&e.reason;r(x&&x.message?x.message:x)});var K={ArrowLeft:37,ArrowUp:38,ArrowRight:39,ArrowDown:40,PageUp:33,PageDown:34,Home:36,End:35," ":32};var S={ArrowUp:[0,-60],ArrowDown:[0,60],PageUp:[0,-480],PageDown:[0,480]," ":[0,480],Home:[0,-1e6],End:[0,1e6],ArrowLeft:[-60,0],ArrowRight:[60,0]};window.addEventListener("message",function(e){var d=e&&e.data;if(e.source!==parent||!d||d.type!=="kell:key"||!K[d.key])return;var t=document.body||document.documentElement,go=true;["keydown","keyup"].forEach(function(n){var ev=new KeyboardEvent(n,{key:d.key,code:d.key===" "?"Space":d.key,shiftKey:!!d.shift,bubbles:true,cancelable:true});try{Object.defineProperty(ev,"keyCode",{get:function(){return K[d.key]}});Object.defineProperty(ev,"which",{get:function(){return K[d.key]}})}catch(x){}t.dispatchEvent(ev);if(n==="keydown"&&ev.defaultPrevented)go=false});if(go){var s=S[d.key];window.scrollBy(s[0],d.shift&&d.key===" "?-s[1]:s[1])}})})();</script>`;

const inject = (t: string): string => {
  const head = t.match(/<head[^>]*>/i);
  if (head && head.index !== undefined) return t.slice(0, head.index + head[0].length) + ERROR_SHIM + t.slice(head.index + head[0].length);
  const html = t.match(/<html[^>]*>/i);
  if (html && html.index !== undefined) return t.slice(0, html.index + html[0].length) + ERROR_SHIM + t.slice(html.index + html[0].length);
  const doctype = t.match(/<!doctype[^>]*>/i);        // never put anything ahead of it: that would drop the page into quirks mode
  if (doctype && doctype.index !== undefined) return t.slice(0, doctype.index + doctype[0].length) + ERROR_SHIM + t.slice(doctype.index + doctype[0].length);
  return ERROR_SHIM + t;
};

export const pageDoc = (t: string): string => /<html[\s>]|<!doctype/i.test(t)
  ? inject(t)
  : `<!DOCTYPE html><html><head><meta charset="utf-8">${ERROR_SHIM}<meta name="viewport" content="width=device-width, initial-scale=1"><style>body{margin:0;font-family:system-ui,sans-serif;background:#fff;color:#171717}</style></head><body>${t}</body></html>`;

const esc = (s: string): string => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

/**
 * A page for a tab of its own: this site's own wrapper around the sandboxed page, so the page still runs with no same-origin access
 * (a bare blob: URL would give it this site's origin). `print` asks the wrapper to open the print dialog once the page has loaded.
 */
export const framedPage = (html: string, title: string, print = false): string =>
  `<!DOCTYPE html><html><head><meta charset="utf-8"><title>${esc(title)}</title><style>html,body{margin:0;height:100%}iframe{border:0;width:100%;height:100%;display:block;background:#fff}</style></head>`
  + `<body><iframe title="${esc(title)}" sandbox="allow-scripts allow-downloads allow-forms allow-modals" referrerpolicy="no-referrer" srcdoc="${esc(pageDoc(html))}"></iframe>`
  + (print ? `<script>addEventListener("load",function(){setTimeout(function(){print()},500)})</script>` : "")
  + `</body></html>`;
