/* Shared session transport for every page, including streamed requests. */
(() => {
  if (window.__knowledgeAgentAuthInstalled) return;
  window.__knowledgeAgentAuthInstalled = true;
  const nativeFetch = window.fetch.bind(window);
  const toastTimers = new WeakMap();
  window.showApiToast = (message) => {
    const text = message instanceof Error ? message.message : String(message || "The request could not be completed.");
    let region = document.querySelector("#api-toast-region");
    if (!region) {
      region = document.createElement("div");
      region.id = "api-toast-region";
      region.className = "api-toast-region";
      region.setAttribute("aria-label", "Notifications");
      document.body.append(region);
    }
    const previous = [...region.querySelectorAll(".api-toast")].find((toast) => toast.dataset.message === text);
    if (previous) {
      clearTimeout(toastTimers.get(previous));
      toastTimers.set(previous, window.setTimeout(() => previous.remove(), 8000));
      return previous;
    }
    const toast = document.createElement("div");
    toast.className = "api-toast";
    toast.dataset.message = text;
    toast.setAttribute("role", "alert");
    const copy = document.createElement("span");
    copy.textContent = text;
    const dismiss = document.createElement("button");
    dismiss.type = "button";
    dismiss.className = "api-toast-dismiss";
    dismiss.setAttribute("aria-label", "Dismiss error");
    dismiss.textContent = "×";
    dismiss.addEventListener("click", () => toast.remove());
    toast.append(copy, dismiss);
    region.append(toast);
    while (region.children.length > 3) region.firstElementChild?.remove();
    toastTimers.set(toast, window.setTimeout(() => toast.remove(), 8000));
    return toast;
  };
  const showResponseFailure = async (response) => {
    let message = "";
    try {
      const payload = await response.clone().json();
      const detail = payload?.detail;
      message = typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? detail.map((item) => item.msg).filter(Boolean).join(" ")
          : typeof payload?.message === "string" ? payload.message : "";
    } catch {
      message = (await response.clone().text()).trim().slice(0, 500);
    }
    window.showApiToast(message || `The request failed (${response.status}).`);
  };
  const isLogin = location.pathname === "/ui/login.html";
  const uploadForms = [...document.querySelectorAll('#template-upload-form, #website-form, body[data-operation="upload"] #operation-form')];
  uploadForms.forEach((form) => { form.querySelector("button").disabled = true; });
  window.accessReady = isLogin ? Promise.resolve(null) : nativeFetch("/v1/auth/me", {credentials: "same-origin"})
    .then(async (response) => {
      if (response.status === 401) {
        location.replace("/ui/login.html");
        throw new Error("Please sign in");
      }
      if (!response.ok) {
        const error = new Error("Login service is unavailable. Refresh to try again.");
        await showResponseFailure(response);
        error.apiToastShown = true;
        throw error;
      }
      const user = await response.json();
      if (sessionStorage.getItem("knowledge-agent:user") !== user.id) {
        Object.keys(sessionStorage).filter((key) => key.startsWith("knowledge-agent:")).forEach((key) => sessionStorage.removeItem(key));
        sessionStorage.setItem("knowledge-agent:user", user.id);
      }
      return user;
    }).catch((error) => {
      if (error.message !== "Please sign in" && !error.apiToastShown) window.showApiToast(error);
      throw error;
    });
  window.fetch = async (input, options = {}) => {
    const url = new URL(input instanceof Request ? input.url : input, location.href);
    if (url.origin !== location.origin || !url.pathname.startsWith("/v1/") || url.pathname === "/v1/auth/login") return nativeFetch(input, options);
    try {
      const user = await window.accessReady;
      const headers = new Headers(options.headers || (input instanceof Request ? input.headers : undefined));
      const method = (options.method || (input instanceof Request ? input.method : "GET")).toUpperCase();
      if (!["GET", "HEAD", "OPTIONS"].includes(method)) headers.set("X-CSRF-Token", user.csrf_token);
      const response = await nativeFetch(input, {...options, headers, credentials: "same-origin"});
      if (response.status === 401) location.replace("/ui/login.html");
      else if (!response.ok && !(response.status === 404 && method === "GET" && url.pathname.startsWith("/v1/chat/sessions/"))) {
        void showResponseFailure(response);
      }
      return response;
    } catch (error) {
      if (!error.apiToastShown) window.showApiToast(error instanceof Error ? error.message : "Unable to reach the API.");
      throw error;
    }
  };
  window.accessVisibility = (form) => {
    const visibility = form.querySelector('[name="visibility"]')?.value || "personal";
    return {visibility, department_id: visibility === "department" ? form.querySelector('[name="department_id"]').value : null};
  };
  const decodeLoginHeadline = () => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const headline = document.querySelector("[data-text-decode]");
    const finalText = headline?.dataset.textDecode;
    if (!headline || !finalText) return;
    const symbols = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789#$%&";
    const start = performance.now();
    const duration = 1100;
    const render = (now) => {
      const progress = Math.min(1, (now - start) / duration);
      const resolved = Math.floor(progress * finalText.length);
      headline.textContent = [...finalText].map((character, index) => {
        if (character === " " || index < resolved) return character;
        return symbols[Math.floor(Math.random() * symbols.length)];
      }).join("");
      if (progress < 1) requestAnimationFrame(render);
      else headline.textContent = finalText;
    };
    requestAnimationFrame(render);
  };
  const setupPage = async () => {
    if (isLogin) {
      decodeLoginHeadline();
      const form = document.querySelector("#login-form");
      const email = form.elements.email;
      const password = form.elements.password;
      const passwordToggle = document.querySelector("#login-password-toggle");
      passwordToggle?.addEventListener("click", () => {
        const visible = password.type === "password";
        password.type = visible ? "text" : "password";
        const label = visible ? "Hide password" : "Show password";
        passwordToggle.setAttribute("aria-label", label);
        passwordToggle.title = label;
        passwordToggle.setAttribute("aria-pressed", String(visible));
      });
      const status = document.querySelector("#login-status");
      const emailError = document.querySelector("#login-email-error");
      const passwordError = document.querySelector("#login-password-error");
      const setFieldError = (input, target, message) => {
        target.textContent = message;
        if (message) input.setAttribute("aria-invalid", "true");
        else input.removeAttribute("aria-invalid");
      };
      const clearErrors = () => {
        status.textContent = "";
        setFieldError(email, emailError, "");
        setFieldError(password, passwordError, "");
      };
      email.addEventListener("input", clearErrors);
      password.addEventListener("input", clearErrors);
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        clearErrors();
        if (!email.value.trim()) {
          setFieldError(email, emailError, "Enter your work email.");
          email.focus();
          return;
        }
        if (!email.validity.valid) {
          setFieldError(email, emailError, "Enter a valid email address.");
          email.focus();
          return;
        }
        if (!password.value) {
          setFieldError(password, passwordError, "Enter your password.");
          password.focus();
          return;
        }
        const button = form.querySelector("button");
        button.disabled = true;
        try {
          const response = await nativeFetch("/v1/auth/login", {method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify({email:form.elements.email.value, password:form.elements.password.value})});
          const data = await response.json();
          if (response.status === 401) {
            status.textContent = "The email or password is incorrect. Check both and try again.";
            return;
          }
          if (response.status === 422) {
            setFieldError(email, emailError, "Enter a valid email address.");
            email.focus();
            return;
          }
          if (!response.ok) {
            const message = response.status >= 500
              ? "Sign-in is temporarily unavailable. Please try again shortly."
              : (typeof data.detail === "string" ? data.detail : "Unable to sign in. Check your details and try again.");
            status.textContent = message;
            if (response.status >= 500) window.showApiToast(message);
            return;
          }
          const requestedPage = new URLSearchParams(location.search).get("next");
          const destination = requestedPage?.startsWith("/ui/") && !requestedPage.startsWith("//")
            ? requestedPage
            : "/ui/";
          location.replace(destination);
        } catch {
          status.textContent = "Could not reach sign-in. Check your connection and try again.";
        }
        finally { button.disabled = false; }
      });
      return;
    }
    try {
      const user = await window.accessReady;
      const nav = document.querySelector(".nav");
      const footer = document.querySelector("#sidebar-account");
      if (nav && footer) {
        const identity = document.createElement("small");
        identity.textContent = user.email;
        const logout = document.createElement("button");
        logout.type = "button"; logout.textContent = "Sign out";
        logout.addEventListener("click", async () => {
          try {
            const response = await fetch("/v1/auth/logout", {method:"POST"});
            if (!response.ok) throw new Error("Unable to sign out. Try again.");
            sessionStorage.clear(); location.replace("/ui/login.html");
          } catch (error) { identity.textContent = error.message; }
        });
        footer.append(identity, logout);
      }
      const forms = uploadForms;
      if (forms.length) {
        const response = await fetch("/v1/departments");
        if (!response.ok) throw new Error("Unable to load departments");
        const departments = await response.json();
        for (const [index, form] of forms.entries()) {
          const fields = document.createElement("fieldset");
          fields.className = "access-fields";
          const legend = document.createElement("legend"); legend.textContent = "Who can access this document?";
          const label = document.createElement("label"); label.htmlFor = `visibility-${index}`; label.textContent = "Visibility";
          const select = document.createElement("select"); select.name = "visibility"; select.id = label.htmlFor;
          select.add(new Option("Personal — only me", "personal"));
          if (user.admin || user.capabilities.includes("upload_shared")) {
            select.add(new Option("Department", "department"));
            select.add(new Option("Organization — everyone in my organization", "organization"));
          }
          const departmentLabel = document.createElement("label"); departmentLabel.textContent = "Department"; departmentLabel.htmlFor = `department-${index}`;
          const department = document.createElement("select"); department.name = "department_id"; department.id = departmentLabel.htmlFor;
          department.add(new Option("Choose a department", ""));
          departments.forEach((item) => department.add(new Option(item.name, item.id)));
          const update = () => { department.hidden = departmentLabel.hidden = select.value !== "department"; department.required = select.value === "department"; };
          select.addEventListener("change", update); update();
          fields.append(legend, label, select, departmentLabel, department);
          form.insertBefore(fields, form.querySelector("button")?.parentElement === form ? form.querySelector("button") : form.firstChild);
          form.querySelector("button").disabled = document.body.dataset.collection === "employees" && !user.admin && !user.capabilities.includes("manage_employees");
          form.addEventListener("formdata", (event) => {
            const values = window.accessVisibility(form);
            event.formData.set("visibility", values.visibility);
            if (values.department_id) event.formData.set("department_id", values.department_id);
            else event.formData.delete("department_id");
          });
        }
      }
    } catch (error) {
      const notice = document.createElement("p"); notice.setAttribute("role", "alert"); notice.textContent = error.message;
      document.querySelector("main")?.prepend(notice);
    }
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", setupPage, { once: true });
  else void setupPage();
})();
