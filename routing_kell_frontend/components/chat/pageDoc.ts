/**
 * A bare fragment (an svg, a div) is wrapped so it has a page to sit in; a whole page is used as it is.
 *
 * Either way a tiny runtime shim is injected first:
 *  1. Script errors inside the sandboxed frame post `{ type: "kell:canvas-error", message, line }` to the viewer
 *     (sandbox keeps `allow-scripts allow-downloads allow-forms`, never `allow-same-origin`).
 *  2. Parent arrow keys (`{ type: "kell:key", key }`) and explicit deck nav (`{ type: "kell:deck-nav", delta }`)
 *     are forwarded into the frame.
 *  3. Universal slide-deck controller: detects class-based slide decks (`.slide`, `[data-slide]`, `<section>` decks)
 *     AND horizontal scroll-snap containers, reports `{ type: "kell:deck-info", count, index }` to `HtmlViewer`,
 *     supports horizontal trackpad swipe / Shift+Wheel, and keeps navigation working even if an LLM truncated the
 *     deck's trailing `<script>` block.
 */
export const ERROR_SHIM = `<script>(function(){
  function r(m,l){try{parent.postMessage({type:"kell:canvas-error",message:String(m||"Script error").slice(0,300),line:l||0},"*")}catch(e){}}
  window.addEventListener("error",function(e){r(e&&e.message,e&&e.lineno)});
  window.addEventListener("unhandledrejection",function(e){var x=e&&e.reason;r(x&&x.message?x.message:x)});

  function getSlides(){
    var s=[].slice.call(document.querySelectorAll(".reveal .slides > section, .slide, [data-slide]"));
    if(s.length>1) return s;
    var secs=[].slice.call(document.querySelectorAll("body > section, main > section, #deck > section, .deck > section"));
    if(secs.length>1){
      var hidden=secs.filter(function(el){var cs=getComputedStyle(el);return cs.display==="none"||cs.opacity==="0"||cs.visibility==="hidden";});
      if(hidden.length>0) return secs;
    }
    return [];
  }
  function getHorizScroller(){
    var cands=[document.scrollingElement,document.documentElement,document.body].concat([].slice.call(document.querySelectorAll("main, section, div")));
    for(var i=0;i<cands.length;i++){
      var el=cands[i];
      if(!el||!el.clientWidth) continue;
      if(el.scrollWidth>el.clientWidth+24){
        var cs=getComputedStyle(el);
        if(el===document.scrollingElement||el===document.documentElement||el===document.body||/auto|scroll/.test(cs.overflowX)) return el;
      }
    }
    return null;
  }
  function activeIndex(slides){
    for(var i=0;i<slides.length;i++){
      if(slides[i].classList.contains("active")||slides[i].classList.contains("present")||slides[i].classList.contains("current")) return i;
    }
    for(var j=0;j<slides.length;j++){
      var cs=getComputedStyle(slides[j]);
      if(cs.display!=="none"&&cs.visibility!=="hidden"&&cs.opacity!=="0") return j;
    }
    return 0;
  }
  function reportDeck(){
    try{
      var slides=getSlides();
      if(slides.length>1){
        parent.postMessage({type:"kell:deck-info",count:slides.length,index:activeIndex(slides)},"*");
        return;
      }
      var hs=getHorizScroller();
      if(hs&&hs.clientWidth>0){
        var count=Math.max(1,Math.round(hs.scrollWidth/hs.clientWidth));
        var idx=Math.max(0,Math.min(count-1,Math.round(hs.scrollLeft/hs.clientWidth)));
        if(count>1) parent.postMessage({type:"kell:deck-info",count:count,index:idx},"*");
      }
    }catch(e){}
  }
  function showSlide(slides,to){
    var n=Math.max(0,Math.min(slides.length-1,to));
    slides.forEach(function(el,i){
      var on=i===n;
      el.classList.toggle("active",on);
      el.classList.toggle("present",on);
      el.classList.toggle("current",on);
      el.style.display=on?"":"none";
      if(on&&el.scrollIntoView){try{el.scrollIntoView({behavior:"smooth",inline:"start",block:"nearest"})}catch(x){}}
    });
    var counter=document.querySelector("[data-slide-counter], .slide-counter, .counter, #counter");
    if(counter) counter.textContent=(n+1)+" / "+slides.length;
    reportDeck();
  }
  function stepDeck(delta){
    var slides=getSlides();
    if(slides.length>1){
      var before=activeIndex(slides);
      var next=Math.max(0,Math.min(slides.length-1,before+delta));
      if(next!==before) showSlide(slides,next);
      return true;
    }
    var hs=getHorizScroller();
    if(hs){
      hs.scrollBy({left:delta*Math.max(240,hs.clientWidth*0.92),behavior:"smooth"});
      setTimeout(reportDeck,260);
      return true;
    }
    return false;
  }

  var K={ArrowLeft:37,ArrowUp:38,ArrowRight:39,ArrowDown:40,PageUp:33,PageDown:34,Home:36,End:35," ":32};
  var S={ArrowUp:[0,-60],ArrowDown:[0,60],PageUp:[0,-480],PageDown:[0,480]," ":[0,480],Home:[0,-1e6],End:[0,1e6],ArrowLeft:[-120,0],ArrowRight:[120,0]};
  window.addEventListener("message",function(e){
    var d=e&&e.data;
    if(e.source!==parent||!d) return;
    if(d.type==="kell:deck-nav"){stepDeck(d.delta>0?1:-1);return;}
    if(d.type==="kell:deck-goto"){var sl=getSlides();if(sl.length>1)showSlide(sl,Number(d.index)||0);return;}
    if(d.type!=="kell:key"||!K[d.key]) return;
    var slides=getSlides();
    var beforeIdx=slides.length>1?activeIndex(slides):-1;
    var t=document.body||document.documentElement,go=true;
    ["keydown","keyup"].forEach(function(n){
      var ev=new KeyboardEvent(n,{key:d.key,code:d.key===" "?"Space":d.key,shiftKey:!!d.shift,bubbles:true,cancelable:true});
      try{Object.defineProperty(ev,"keyCode",{get:function(){return K[d.key]}});Object.defineProperty(ev,"which",{get:function(){return K[d.key]}})}catch(x){}
      t.dispatchEvent(ev);
      if(n==="keydown"&&ev.defaultPrevented) go=false;
    });
    setTimeout(function(){
      if(slides.length>1){
        var afterIdx=activeIndex(slides);
        if(afterIdx===beforeIdx&&(d.key==="ArrowRight"||d.key==="PageDown"||d.key==="ArrowLeft"||d.key==="PageUp"||d.key===" ")){
          var delta=(d.key==="ArrowLeft"||d.key==="PageUp"||(d.key===" "&&d.shift))?-1:1;
          stepDeck(delta);
          return;
        }
        reportDeck();
        return;
      }
      if(go){
        var hs=getHorizScroller();
        if(hs&&(d.key==="ArrowLeft"||d.key==="ArrowRight")){
          hs.scrollBy({left:d.key==="ArrowRight"?Math.max(180,hs.clientWidth*0.85):-Math.max(180,hs.clientWidth*0.85),behavior:"smooth"});
          setTimeout(reportDeck,260);
          return;
        }
        var s=S[d.key];
        window.scrollBy(s[0],d.shift&&d.key===" "?-s[1]:s[1]);
      }
    },25);
  });

  var lastWheel=0;
  window.addEventListener("wheel",function(e){
    var slides=getSlides();
    var horiz=Math.abs(e.deltaX)>Math.abs(e.deltaY)&&Math.abs(e.deltaX)>18;
    var shiftWheel=e.shiftKey&&Math.abs(e.deltaY)>8;
    if(slides.length>1&&(horiz||shiftWheel)){
      e.preventDefault();
      var now=Date.now();
      if(now-lastWheel<320) return;
      lastWheel=now;
      var delta=(horiz?e.deltaX:e.deltaY)>0?1:-1;
      stepDeck(delta);
    }else if(shiftWheel){
      var hs=getHorizScroller();
      if(hs){e.preventDefault();hs.scrollLeft+=e.deltaY;setTimeout(reportDeck,150);}
    }
  },{passive:false});

  document.addEventListener("click",function(e){
    var slides=getSlides();
    if(slides.length<=1){setTimeout(reportDeck,60);return;}
    var btn=e.target&&e.target.closest?e.target.closest("button, a, [role='button']"):null;
    if(!btn){setTimeout(reportDeck,60);return;}
    var id=(btn.id||"").toLowerCase();
    var cls=(typeof btn.className==="string"?btn.className:"").toLowerCase();
    var aria=(btn.getAttribute("aria-label")||"").toLowerCase();
    var txt=(btn.textContent||"").trim().toLowerCase();
    var isPrev=id==="prev"||id==="prevbtn"||id.indexOf("prev")>=0||btn.hasAttribute("data-prev")||cls.indexOf("prev")>=0||aria.indexOf("prev")>=0||txt==="←"||txt==="‹"||txt==="prev"||txt==="previous";
    var isNext=id==="next"||id==="nextbtn"||id.indexOf("next")>=0||btn.hasAttribute("data-next")||cls.indexOf("next")>=0||aria.indexOf("next")>=0||txt==="→"||txt==="›"||txt==="next";
    if(!isPrev&&!isNext){setTimeout(reportDeck,60);return;}
    var before=activeIndex(slides);
    setTimeout(function(){
      if(activeIndex(slides)===before){stepDeck(isNext?1:-1);}
      else{reportDeck();}
    },35);
  },true);
  window.addEventListener("DOMContentLoaded",function(){reportDeck();});
  window.addEventListener("load",function(){setTimeout(reportDeck,120);});
})();</script>`;

/** Close an unclosed trailing <script> tag from a token-truncated LLM HTML output so the DOM stays intact. */
function repairTruncatedHtml(t: string): string {
  const opens = (t.match(/<script\b[^>]*>/gi) || []).length;
  const closes = (t.match(/<\/script>/gi) || []).length;
  if (opens > closes) {
    const lastOpen = t.toLowerCase().lastIndexOf("<script");
    if (lastOpen > 0) {
      // Drop the half-written trailing script block so it doesn't throw a syntax error or break the deck shim.
      return `${t.slice(0, lastOpen)}\n</body></html>`;
    }
  }
  return t;
}

/**
 * Immutable CSP injected into every AI-generated HTML artifact rendered in a sandboxed iframe.
 * Blocks `fetch`/beacon (`connect-src 'none'`) and external image-beacon exfiltration (`img-src data: blob:`)
 * while allowing self-contained inline scripts, styles, SVGs, data-URI images, and charts.
 */
export const CANVAS_CSP_META =
  `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; media-src data: blob:; connect-src 'none'; form-action 'none'; base-uri 'none'; object-src 'none';">`;

const HEAD_SHIM = CANVAS_CSP_META + ERROR_SHIM;

const inject = (t: string): string => {
  const safe = repairTruncatedHtml(t);
  const head = safe.match(/<head[^>]*>/i);
  if (head && head.index !== undefined) return safe.slice(0, head.index + head[0].length) + HEAD_SHIM + safe.slice(head.index + head[0].length);
  const html = safe.match(/<html[^>]*>/i);
  if (html && html.index !== undefined) return safe.slice(0, html.index + html[0].length) + HEAD_SHIM + safe.slice(html.index + html[0].length);
  const doctype = safe.match(/<!doctype[^>]*>/i);        // never put anything ahead of it: that would drop the page into quirks mode
  if (doctype && doctype.index !== undefined) return safe.slice(0, doctype.index + doctype[0].length) + HEAD_SHIM + safe.slice(doctype.index + doctype[0].length);
  return HEAD_SHIM + safe;
};

export const pageDoc = (t: string): string => /<html[\s>]|<!doctype/i.test(t)
  ? inject(t)
  : `<!DOCTYPE html><html><head><meta charset="utf-8">${HEAD_SHIM}<meta name="viewport" content="width=device-width,initial-scale=1"><style>body{margin:0;font-family:system-ui,sans-serif;background:#fff;color:#171717}</style></head><body>${t}</body></html>`;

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
