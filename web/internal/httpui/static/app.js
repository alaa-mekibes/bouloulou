(function () {
  "use strict";

  if (window.htmx && window.htmx.config) {
    window.htmx.config.includeIndicatorStyles = false;
  }

  function isConnectedElement(element) {
    return !!(element && element.isConnected && element.nodeType === 1);
  }

  function focusElement(element) {
    if (!isConnectedElement(element) || typeof element.focus !== "function") {
      return false;
    }
    if (!element.hasAttribute("tabindex") && !/^(A|BUTTON|INPUT|SELECT|TEXTAREA|SUMMARY)$/i.test(element.tagName)) {
      element.setAttribute("tabindex", "-1");
    }
    element.focus();
    return document.activeElement === element;
  }

  function applyThemeFromDocument() {
    var checked = document.querySelector('input[name="theme"]:checked');
    if (checked && checked.value) {
      document.documentElement.dataset.theme = checked.value;
    }
  }

  function clearErrors(container) {
    if (!container || !container.querySelectorAll) {
      return;
    }
    var errors = container.querySelectorAll("[data-htmx-error]");
    for (var i = errors.length - 1; i >= 0; i--) {
      errors[i].remove();
    }
  }

  function openDialog(dialog, opener) {
    if (!dialog || typeof dialog.showModal !== "function") {
      return;
    }
    clearErrors(dialog);
    dialog._opener = opener || null;
    if (!dialog._closeBound) {
      dialog._closeBound = true;
      dialog.addEventListener("close", function () {
        var returnTo = dialog._opener;
        dialog._opener = null;
        if (isConnectedElement(returnTo) && typeof returnTo.focus === "function") {
          returnTo.focus();
        }
      });
    }
    dialog.showModal();
    var cancel = dialog.querySelector("[data-dialog-close]");
    if (cancel) {
      cancel.focus();
    }
  }

  function closeDialog(dialog) {
    if (dialog && dialog.open) {
      dialog.close();
    }
  }

  function requestElement(event) {
    if (event && event.detail && event.detail.elt) {
      return event.detail.elt;
    }
    if (event && event.detail && event.detail.requestConfig && event.detail.requestConfig.elt) {
      return event.detail.requestConfig.elt;
    }
    return event && event.target && event.target.nodeType === 1 ? event.target : null;
  }

  function requestContainer(event) {
    var elt = requestElement(event);
    var dialog = elt && elt.closest ? elt.closest("dialog") : null;
    if (dialog && dialog.open) {
      return dialog;
    }
    var selector = elt && elt.getAttribute ? elt.getAttribute("hx-target") : "";
    var target = null;
    if (selector && selector !== "body") {
      try {
        target = document.querySelector(selector);
      } catch (err) {
        target = null;
      }
    }
    if (!target && elt && elt.closest) {
      target = elt.closest("form") || elt;
    }
    if (!target || target === document.body) {
      target = document.querySelector("#main-content") || document.body;
    }
    return target;
  }

  function responseErrorMessage(event) {
    var detail = event && event.detail ? event.detail : {};
    var type = event ? event.type : "";
    if (type === "htmx:timeout") {
      return "The request timed out. Try again.";
    }
    if (type === "htmx:sendError") {
      return "Network error. Check your connection and try again.";
    }
    var xhr = detail.xhr;
    var status = xhr && typeof xhr.status === "number" ? xhr.status : 0;
    if (xhr && typeof xhr.responseText === "string" && xhr.responseText.length > 0 && xhr.responseText.length <= 8192) {
      var text = "";
      try {
        var doc = new DOMParser().parseFromString(xhr.responseText, "text/html");
        text = (doc.body && doc.body.textContent ? doc.body.textContent : "").replace(/\s+/g, " ").trim();
      } catch (err) {
        text = "";
      }
      if (text) {
        return text;
      }
    }
    if (status === 400) {
      return "The request was not valid. Check the form and try again.";
    }
    if (status === 401 || status === 403) {
      return "The request was rejected. Reload the page and try again.";
    }
    if (status >= 500) {
      return "The server returned an error. Try again.";
    }
    return "The request could not be completed. Try again.";
  }

  function showRequestError(event) {
    var container = requestContainer(event);
    if (!isConnectedElement(container)) {
      container = document.querySelector("#main-content") || document.body;
    }
    if (!isConnectedElement(container)) {
      return;
    }
    clearErrors(container);
    var alert = document.createElement("div");
    alert.setAttribute("data-htmx-error", "");
    alert.setAttribute("role", "alert");
    alert.className = "alert alert-error";
    var message = document.createElement("p");
    message.className = "font-medium";
    message.textContent = responseErrorMessage(event);
    alert.appendChild(message);
    if (container.tagName === "DIALOG") {
      var content = container.querySelector("div") || container;
      var form = content.querySelector("form");
      if (form && form.parentNode === content) {
        content.insertBefore(alert, form);
      } else {
        content.insertBefore(alert, content.firstChild);
      }
    } else {
      container.insertBefore(alert, container.firstChild);
    }
    focusElement(alert);
  }

  function freshTargetFor(elt) {
    var selector = elt && elt.getAttribute ? elt.getAttribute("hx-target") : "";
    var scope = null;
    if (selector) {
      if (selector === "body") {
        scope = document.body;
      } else {
        try {
          scope = document.querySelector(selector);
        } catch (err) {
          scope = null;
        }
      }
    }
    if (!scope) {
      scope = document.querySelector("#main-content") || document.body;
    }
    return scope;
  }

  function focusAfterSuccess(elt) {
    var scope = freshTargetFor(elt);
    var candidate = null;
    if (scope && scope.matches && scope.matches("[data-feedback], .alert, [role=alert], [role=status]")) {
      candidate = scope;
    } else if (scope && scope.querySelector) {
      candidate = scope.querySelector("[data-feedback], .alert, [role=alert], [role=status]:not(.htmx-indicator)");
    }
    if (focusElement(candidate)) {
      return;
    }
    if (focusElement(scope)) {
      return;
    }
    focusElement(document.querySelector("#main-content") || document.body);
  }

  document.addEventListener("click", function (event) {
    var opener = event.target.closest ? event.target.closest("[data-dialog-open]") : null;
    if (opener) {
      var dialog = document.getElementById(opener.getAttribute("data-dialog-open"));
      if (dialog) {
        event.preventDefault();
        openDialog(dialog, opener);
      }
      return;
    }
    var closer = event.target.closest ? event.target.closest("[data-dialog-close]") : null;
    if (closer) {
      closeDialog(closer.closest("dialog"));
      return;
    }
    var confirmer = event.target.closest ? event.target.closest("[data-dialog-confirm]") : null;
    if (confirmer) {
      var modal = confirmer.closest("dialog");
      var pending = modal && modal._pending;
      if (!pending || !pending.form.isConnected) {
        closeDialog(modal);
        return;
      }
      var field = document.createElement("input");
      field.type = "hidden";
      field.name = pending.button.getAttribute("data-confirm-field") || "confirm";
      field.value = "yes";
      pending.form.appendChild(field);
      pending.form._confirmed = true;
      closeDialog(modal);
      pending.form.requestSubmit(pending.button);
    }
  });

  document.addEventListener("submit", function (event) {
    var button = event.submitter;
    var form = event.target;
    if (!button || !button.hasAttribute("data-confirm-dialog") || form._confirmed) {
      if (form._confirmed) {
        form._confirmed = false;
      }
      return;
    }
    var condition = button.getAttribute("data-confirm-if");
    if (condition && !(form.querySelector("#" + condition) || {}).value) {
      return;
    }
    var dialog = document.getElementById(button.getAttribute("data-confirm-dialog"));
    if (!dialog || !form.reportValidity()) {
      event.preventDefault();
      return;
    }
    event.preventDefault();
    event.stopImmediatePropagation();
    var name = form.querySelector('[name="id"], [name="value"], [name="name"]');
    var detail = dialog.querySelector("[data-confirm-subject]");
    if (detail) {
      detail.textContent = name ? name.value : "";
      detail.hidden = !name;
    }
    dialog._pending = { form: form, button: button };
    openDialog(dialog, button);
  }, true);

  document.addEventListener("submit", function (event) {
    var form = event.target && event.target.closest ? event.target.closest("[data-busy-form]") : null;
    if (!form || event.defaultPrevented) {
      return;
    }
    if (form.getAttribute("data-busy") === "1") {
      event.preventDefault();
      return;
    }
    form.setAttribute("data-busy", "1");
    var status = form.querySelector("[data-busy-status]");
    if (status) {
      status.textContent = form.getAttribute("data-busy-message") || "Working. This can take several minutes.";
    }
    var buttons = form.querySelectorAll("button[type=submit]");
    setTimeout(function () {
      for (var i = 0; i < buttons.length; i++) {
        buttons[i].disabled = true;
      }
    }, 0);
  }, true);

  document.addEventListener("htmx:beforeRequest", function (event) {
    var elt = requestElement(event);
    var dialog = elt && elt.closest ? elt.closest("dialog") : null;
    if (dialog && dialog.open) {
      clearErrors(dialog);
      return;
    }
    clearErrors(requestContainer(event));
  });

  var liveSource = null;
  function setConnection(state, text, mode) {
    state.textContent = text;
    state.dataset.connection = mode === "connected" ? "online" : (mode === "connecting" ? "connecting" : "offline");
  }
  function renderLogLine(line) {
    var element = document.createElement("span");
    var level = /\b(ERROR|SEVERE|FATAL)\b/i.test(line) ? "error" :
      (/\bWARN(?:ING)?\b/i.test(line) ? "warn" :
        (/\b(DEBUG|TRACE)\b/i.test(line) ? "debug" : "info"));
    element.className = "log-line log-level-" + level;
    var time = /^\[[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?\]/.exec(line);
    if (time) {
      var stamp = document.createElement("span");
      stamp.className = "log-time";
      stamp.textContent = time[0];
      element.appendChild(stamp);
      element.appendChild(document.createTextNode(line.slice(time[0].length)));
    } else {
      element.textContent = line;
    }
    return element;
  }
  document.addEventListener("click", function (event) {
    var control = event.target.closest ? event.target.closest("[data-copy-log], [data-pause-log], [data-autoscroll]") : null;
    if (!control) {
      return;
    }
    var shell = control.closest("[data-log-shell]");
    var output = shell && shell.querySelector("[data-log-output]");
    if (!output) {
      return;
    }
    if (control.hasAttribute("data-copy-log")) {
      var lines = Array.prototype.map.call(output.querySelectorAll(".log-line"), function (item) { return item.textContent; });
      if (navigator.clipboard && lines.length) {
        navigator.clipboard.writeText(lines.join("\n")).then(function () {
          control.querySelector("span").textContent = "Copied";
        }, function () {
          control.querySelector("span").textContent = "Copy failed";
        });
      } else {
        control.querySelector("span").textContent = lines.length ? "Copy unavailable" : "Nothing to copy";
      }
    } else if (control.hasAttribute("data-pause-log")) {
      var paused = control.getAttribute("aria-pressed") !== "true";
      control.setAttribute("aria-pressed", paused ? "true" : "false");
      control.querySelector("span").textContent = paused ? "Resume" : "Pause";
    } else {
      var auto = control.getAttribute("aria-pressed") !== "true";
      control.setAttribute("aria-pressed", auto ? "true" : "false");
      control.textContent = auto ? "Auto-scroll on" : "Auto-scroll off";
    }
  });
  function connectLiveLogs() {
    if (liveSource) {
      liveSource.close();
      liveSource = null;
    }
    var output = document.querySelector("[data-live-log]");
    var state = document.querySelector("[data-live-state]");
    var empty = document.querySelector("[data-live-empty]");
    var shell = output && output.closest("[data-log-shell]");
    if (!output || !state || typeof EventSource === "undefined") {
      return;
    }
    var source = new EventSource("/events");
    liveSource = source;
    source.onopen = function () {
      setConnection(state, "Connected", "connected");
    };
    source.addEventListener("log", function (event) {
      var line;
      try {
        line = JSON.parse(event.data);
      } catch (_) {
        setConnection(state, "Invalid data. Reload this page.", "error");
        source.close();
        return;
      }
      if (typeof line !== "string") {
        return;
      }
      if (shell && shell.querySelector('[data-pause-log][aria-pressed="true"]')) {
        return;
      }
      output.hidden = false;
      if (empty) {
        empty.hidden = true;
      }
      output.appendChild(renderLogLine(line));
      while (output.textContent.length > 65536 && output.firstChild) {
        output.firstChild.remove();
      }
      if (shell && shell.querySelector('[data-autoscroll][aria-pressed="true"]')) {
        output.scrollTop = output.scrollHeight;
      }
      setConnection(state, "Live", "connected");
    });
    source.addEventListener("status", function (event) {
      try {
        setConnection(state, JSON.parse(event.data), "error");
      } catch (_) {
        setConnection(state, "Live logs unavailable", "error");
      }
      source.close();
    });
    source.onerror = function () {
      if (source.readyState !== EventSource.CLOSED) {
        setConnection(state, "Reconnecting", "connecting");
      }
    };
  }

  function connectLiveMetrics() {
    var state = document.querySelector("[data-monitor-state]");
    if (!state) {
      return;
    }
    if (typeof EventSource === "undefined") {
      setConnection(state, "Use Refresh for readings", "error");
      return;
    }
    var source = new EventSource("/events?topic=metrics");
    liveSource = source;
    source.onopen = function () {
      setConnection(state, "Live", "connected");
    };
    source.addEventListener("metrics", function (event) {
      var readings;
      try {
        readings = JSON.parse(event.data);
      } catch (_) {
        setConnection(state, "Invalid data. Refresh this page.", "error");
        source.close();
        return;
      }
      ["cpu", "memory", "memory_percent", "host_disk", "uptime"].forEach(function (key) {
        var target = document.querySelector('[data-live-metric="' + key + '"]');
        if (target && typeof readings[key] === "string") {
          target.textContent = readings[key];
        }
      });
      ["cpu_percent", "memory_percent_value", "disk_percent"].forEach(function (key) {
        var target = document.querySelector('[data-live-progress="' + key + '"]');
        if (target && typeof readings[key] === "number" && Number.isFinite(readings[key])) {
          target.value = Math.max(0, Math.min(100, readings[key]));
          target.dataset.level = readings[key] >= 90 ? "full" : (readings[key] >= 75 ? "high" : "ok");
        }
      });
      setConnection(state, "Live", "connected");
    });
    source.addEventListener("status", function () {
      setConnection(state, "Unavailable. Refresh after server starts.", "error");
      source.close();
    });
    source.onerror = function () {
      if (source.readyState !== EventSource.CLOSED) {
        setConnection(state, "Reconnecting", "connecting");
      }
    };
  }

  document.addEventListener("htmx:afterSwap", function () {
    applyThemeFromDocument();
    connectLiveLogs();
    connectLiveMetrics();
  });

  document.addEventListener("htmx:afterRequest", function (event) {
    var elt = requestElement(event);
    var successful = !!(event.detail && event.detail.successful);
    var form = elt && elt.closest ? elt.closest("[data-confirm-form]") : null;
    if (form) {
      var dialog = form.closest("dialog");
      if (!successful) {
        return;
      }
      if (dialog) {
        dialog._opener = null;
        if (dialog.open) {
          dialog.close();
        }
      }
    }
    if (!successful) {
      showRequestError(event);
      return;
    }
    focusAfterSuccess(elt);
    applyThemeFromDocument();
  });

  function handleHTMXError(event) {
    showRequestError(event);
  }

  ["htmx:responseError", "htmx:sendError", "htmx:timeout"].forEach(function (name) {
    document.addEventListener(name, handleHTMXError);
  });

  applyThemeFromDocument();
  document.addEventListener("DOMContentLoaded", function () {
    applyThemeFromDocument();
  connectLiveLogs();
  connectLiveMetrics();
  });
})();
