/*jslint browser: true */
/*global window */
/* On a page of the site with frames that show HTML that is not the site's
 * (RepUtils.framed_page_frame): a frame takes the height its page says. */
(function () {
  "use strict";
  if (window.reportekFramedPageHost) {
    return;
  }
  window.reportekFramedPageHost = true;
  var MAX_HEIGHT = 200000;

  window.addEventListener("message", function (event) {
    var data = event.data;
    if (!data || typeof data.reportekFramedPageHeight !== "number") {
      return;
    }
    var frames = document.querySelectorAll("iframe.framed-page");
    for (var i = 0; i < frames.length; i++) {
      // only the frame the message comes from
      if (frames[i].contentWindow === event.source) {
        var height = Math.min(
          Math.max(Math.ceil(data.reportekFramedPageHeight), 50),
          MAX_HEIGHT
        );
        frames[i].style.height = height + "px";
      }
    }
  });
})();
