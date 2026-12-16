/*jslint browser: true */
/*global window, ResizeObserver */
/* In a page shown in a frame of a page of the site (RepUtils.framed_page):
 * tells the page around it its height, and opens the links the user clicks
 * in that page, not in the frame. */
(function () {
  "use strict";
  if (window.parent === window) {
    return;
  }
  var lastHeight = 0;

  function report() {
    var body = document.body;
    if (!body) {
      return;
    }
    // of the content, not of the frame (that of the root element is at
    // least the height of the frame)
    var style = window.getComputedStyle(body);
    var height = Math.ceil(
      Math.max(body.scrollHeight, body.getBoundingClientRect().height) +
        (parseFloat(style.marginTop) || 0) +
        (parseFloat(style.marginBottom) || 0)
    );
    if (height !== lastHeight) {
      lastHeight = height;
      // only a height: the page around may be on any origin
      window.parent.postMessage({ reportekFramedPageHeight: height }, "*");
    }
  }

  window.addEventListener("load", report);
  if (window.ResizeObserver) {
    new ResizeObserver(report).observe(document.body);
  } else {
    window.setInterval(report, 500);
  }
  report();

  var JAVASCRIPT_URL = /^\s*javascript:/i;

  function clickedLink(event) {
    if (event.target && event.target.closest) {
      return event.target.closest("a[href]");
    }
    return null;
  }

  document.addEventListener(
    "click",
    function (event) {
      var link = clickedLink(event);
      if (!link || link.target) {
        return;
      }
      var href = link.getAttribute("href") || "";
      // what the scripts of the page do in it
      if (href.trim().charAt(0) === "#" || JAVASCRIPT_URL.test(href)) {
        return;
      }
      link.target = "_top";
    },
    true
  );

  // A frame in a sandbox (without allow-same-origin) does not run its
  // javascript: links in Chromium: run their code as the link would, after
  // the handlers of the page (that may cancel the click).
  document.addEventListener("click", function (event) {
    var link = clickedLink(event);
    if (!link || event.defaultPrevented) {
      return;
    }
    var href = link.getAttribute("href") || "";
    if (!JAVASCRIPT_URL.test(href)) {
      return;
    }
    event.preventDefault();
    var code = href.replace(JAVASCRIPT_URL, "");
    try {
      code = decodeURIComponent(code);
    } catch (error) {
      // run as it is
    }
    // in the global scope, as a javascript: link: an inline script, not
    // eval, so that the site's Content-Security-Policy needs no
    // 'unsafe-eval' ('unsafe-inline' is enough, as for the page's own
    // scripts). A nonce or a hash in its script-src would block it (browsers
    // then ignore 'unsafe-inline').
    var script = document.createElement("script");
    script.text = code;
    (document.head || document.documentElement).appendChild(script);
    // the code may have removed it (emptied the head, replaced the page)
    if (script.parentNode) {
      script.parentNode.removeChild(script);
    }
  });
})();
