(function () {
  "use strict";

  const standalone = window.matchMedia("(display-mode: standalone)").matches
    || window.navigator.standalone === true;
  const ua = window.navigator.userAgent || "";
  const isIOS = /iPad|iPhone|iPod/.test(ua)
    || (window.navigator.platform === "MacIntel" && window.navigator.maxTouchPoints > 1);

  if (!standalone) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "pwa-install-button";
    button.textContent = "安裝 ERP";
    button.setAttribute("aria-label", "將黃金珠寶 ERP 安裝到主畫面");
    button.hidden = true;

    const style = document.createElement("style");
    style.textContent = [
      ".pwa-install-button{position:fixed;right:14px;bottom:calc(14px + env(safe-area-inset-bottom));z-index:9998;min-height:44px;padding:10px 15px;border:1px solid #d7bd7b;border-radius:999px;background:#526f59;color:#fff;font:700 13px system-ui,-apple-system,'Noto Sans TC',sans-serif;box-shadow:0 4px 16px #263b3026}",
      ".pwa-install-button[hidden]{display:none!important}",
      ".pwa-install-dialog{max-width:min(90vw,380px);border:1px solid #d9dfd5;border-radius:16px;padding:20px;color:#344238;background:#fff;box-shadow:0 12px 40px #18251b33;font:14px/1.7 system-ui,-apple-system,'Noto Sans TC',sans-serif}",
      ".pwa-install-dialog::backdrop{background:#18251b66}",
      ".pwa-install-dialog button{min-height:44px;margin-top:12px;padding:8px 16px;border:0;border-radius:10px;background:#668c70;color:#fff;font:700 14px system-ui,-apple-system,'Noto Sans TC',sans-serif}"
    ].join("");
    document.head.appendChild(style);
    document.body.appendChild(button);

    let installPrompt = null;
    window.addEventListener("beforeinstallprompt", function (event) {
      event.preventDefault();
      installPrompt = event;
      button.hidden = false;
    });

    if (isIOS) button.hidden = false;

    button.addEventListener("click", async function () {
      if (installPrompt) {
        installPrompt.prompt();
        await installPrompt.userChoice;
        installPrompt = null;
        button.hidden = true;
        return;
      }
      if (isIOS) {
        const dialog = document.createElement("dialog");
        dialog.className = "pwa-install-dialog";
        const title = document.createElement("strong");
        title.textContent = "將 ERP 加入主畫面";
        const message = document.createElement("p");
        message.textContent = "請使用 Safari 開啟本系統，點選「分享」圖示，再選擇「加入主畫面」。完成後就能像 App 一樣從桌面啟動。";
        const close = document.createElement("button");
        close.type = "button";
        close.textContent = "知道了";
        close.addEventListener("click", function () { dialog.close(); dialog.remove(); });
        dialog.append(title, message, close);
        document.body.appendChild(dialog);
        dialog.showModal();
      }
    });

    window.addEventListener("appinstalled", function () {
      button.hidden = true;
    });
  }

  if ("serviceWorker" in navigator && window.location.protocol === "https:") {
    window.addEventListener("load", function () {
      navigator.serviceWorker.register("/service-worker.js", { scope: "/" }).catch(function () {
        /* PWA enhancements are optional; the ordinary web app remains usable. */
      });
    });
  }
})();

