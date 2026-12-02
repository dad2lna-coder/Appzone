(function () {
  const dialog = document.querySelector("#idea-dialog");
  const openButton = document.querySelector("#idea-open");
  if (!dialog || !openButton) return;

  const STORAGE_KEY = "appzone.ideaDraft";
  const PULLS_URL = "https://github.com/dad2lna-coder/Appzone/pulls";
  const FIELDS = [
    { key: "description", heading: "Description", rows: 2 },
    { key: "problem", heading: "Problem", rows: 2 },
    { key: "users", heading: "Intended users", rows: 2 },
    { key: "features", heading: "Main features", rows: 4, features: true },
    { key: "inputs", heading: "Inputs", rows: 2 },
    { key: "outputs", heading: "Outputs", rows: 2 },
    { key: "ui", heading: "UI preferences", rows: 2 },
    { key: "technical", heading: "Technical requirements", rows: 2 },
    { key: "notes", heading: "Notes", rows: 2 },
  ];

  const inputs = {};
  let apps = [];
  let categoryBox = null;
  let otherInput = null;
  let fileLine = null;
  let warning = null;
  let preview = null;
  let tooLong = null;
  let note = null;
  let submitButton = null;
  let copyButton = null;
  let copyTimer = 0;
  let savedCategories = [];

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function normalize(value) {
    return String(value == null ? "" : value).replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  }

  function slugify(name) {
    return normalize(name)
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 40)
      .replace(/-+$/g, "");
  }

  function loadDraft() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return null;
      const data = JSON.parse(raw);
      return data && typeof data === "object" ? data : null;
    } catch {
      return null;
    }
  }

  function currentCategories() {
    const checked = categoryBox
      ? Array.from(categoryBox.querySelectorAll("input[type=checkbox]:checked")).map((box) => box.value)
      : [];
    const other = otherInput
      ? normalize(otherInput.value)
          .split(",")
          .map((item) => item.trim())
          .filter(Boolean)
      : [];
    const seen = new Set();
    const items = [];
    checked.concat(other).forEach((item) => {
      if (seen.has(item)) return;
      seen.add(item);
      items.push(item);
    });
    return items;
  }

  function draftFromForm() {
    const data = { categories: currentCategories(), other: otherInput ? otherInput.value : "" };
    data.name = inputs.name ? inputs.name.value : "";
    FIELDS.forEach((field) => {
      data[field.key] = inputs[field.key] ? inputs[field.key].value : "";
    });
    return data;
  }

  function saveDraft() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(draftFromForm()));
    } catch {
      // Private mode can refuse storage. The form still works.
    }
  }

  function clearDraft() {
    try {
      localStorage.removeItem(STORAGE_KEY);
    } catch {
      // Ignore storage failures.
    }
  }

  function featureLines(value) {
    return normalize(value)
      .split("\n")
      .map((line) => line.trim())
      .filter(Boolean);
  }

  function markdown() {
    const name = normalize(inputs.name.value).trim();
    const parts = [];
    if (name) parts.push("# Application: " + name);

    function prose(heading, value) {
      const text = normalize(value).trim();
      if (!text) return;
      parts.push("## " + heading + "\n\n" + text);
    }

    FIELDS.forEach((field) => {
      if (field.features) {
        const lines = featureLines(inputs[field.key].value);
        if (!lines.length) return;
        parts.push("## " + field.heading + "\n\n" + lines.map((line) => "- " + line).join("\n"));
        return;
      }
      if (field.key === "notes") return;
      prose(field.heading, inputs[field.key].value);
    });

    const categories = currentCategories();
    if (categories.length) {
      parts.push("## Categories\n\n" + categories.map((item) => "- " + item).join("\n"));
    }

    prose("Notes", inputs.notes.value);
    return parts.join("\n\n").trim();
  }

  function githubUrl(slug, body) {
    return (
      "https://github.com/dad2lna-coder/Appzone/new/main?filename=ideas/inbox/" +
      slug +
      ".md&value=" +
      encodeURIComponent(body)
    );
  }

  function knownCategories() {
    const names = new Set();
    apps.forEach((app) => {
      (app.categories || []).forEach((name) => {
        if (name) names.add(String(name));
      });
    });
    return Array.from(names).sort((a, b) => a.localeCompare(b));
  }

  function collision(slug) {
    if (!slug) return null;
    return apps.find((app) => app && (app.id === slug || app.folder === slug)) || null;
  }

  function renderCategories() {
    if (!categoryBox) return;
    const selected = new Set(savedCategories);
    categoryBox.replaceChildren(
      ...knownCategories().map((name) => {
        const label = el("label", "idea-check");
        const box = document.createElement("input");
        box.type = "checkbox";
        box.value = name;
        box.checked = selected.has(name);
        box.addEventListener("change", () => {
          savedCategories = currentCategories();
          saveDraft();
          render();
        });
        label.append(box, document.createTextNode(name));
        return label;
      }),
    );
  }

  function render() {
    const name = normalize(inputs.name.value).trim();
    const slug = slugify(name);
    const body = markdown();
    const url = slug ? githubUrl(slug, body) : "";
    const hit = collision(slug);
    const long = Boolean(url) && url.length > 7000;

    fileLine.textContent = slug ? "File name: ideas/inbox/" + slug + ".md" : "File name: ideas/inbox/";
    preview.value = body;
    warning.hidden = !hit;
    warning.textContent = hit
      ? "This name matches an existing app (" + (hit.folder || hit.id) + "). The scaffold will fail unless you rename it."
      : "";
    tooLong.hidden = !long;
    submitButton.disabled = !slug || long;
    submitButton.dataset.url = url;
  }

  function showCopied() {
    copyButton.textContent = "Copied";
    window.clearTimeout(copyTimer);
    copyTimer = window.setTimeout(() => {
      copyButton.textContent = "Copy Markdown";
    }, 2000);
  }

  function copyMarkdown() {
    const text = markdown();
    const clipboard = navigator.clipboard;
    if (!clipboard || typeof clipboard.writeText !== "function") {
      preview.removeAttribute("readonly");
      preview.focus();
      preview.select();
      preview.setAttribute("readonly", "");
      return;
    }
    clipboard.writeText(text).then(showCopied).catch(() => {
      preview.removeAttribute("readonly");
      preview.focus();
      preview.select();
      preview.setAttribute("readonly", "");
    });
  }

  function showNote(name) {
    note.replaceChildren();
    note.append(
      document.createTextNode(
        "Tap Commit changes on GitHub. A pull request named 'feat(apps): scaffold " +
          name +
          "' appears in about a minute. ",
      ),
    );
    const link = el("a", null, "View pull requests");
    link.href = PULLS_URL;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    note.append(link);
    note.hidden = false;
  }

  function resetForm() {
    inputs.name.value = "";
    FIELDS.forEach((field) => {
      inputs[field.key].value = "";
    });
    if (otherInput) otherInput.value = "";
    savedCategories = [];
    if (categoryBox) {
      categoryBox.querySelectorAll("input[type=checkbox]").forEach((box) => {
        box.checked = false;
      });
    }
    clearDraft();
    render();
  }

  function submitIdea() {
    const name = normalize(inputs.name.value).trim();
    const slug = slugify(name);
    const body = markdown();
    const url = githubUrl(slug, body);
    if (!slug || url.length > 7000) {
      render();
      return;
    }
    const hit = collision(slug);
    if (hit && !window.confirm("This name matches an existing app (" + (hit.folder || hit.id) + "). Open GitHub anyway?")) {
      return;
    }
    window.open(url, "_blank", "noopener,noreferrer");
    resetForm();
    showNote(name);
  }

  function fieldControl(field, value) {
    const textarea = document.createElement("textarea");
    textarea.rows = field.rows;
    textarea.value = value || "";
    if (field.features) textarea.placeholder = "One feature per line";
    inputs[field.key] = textarea;
    textarea.addEventListener("input", () => {
      saveDraft();
      render();
    });
    return textarea;
  }

  function build() {
    const draft = loadDraft() || {};
    savedCategories = Array.isArray(draft.categories) ? draft.categories.slice() : [];

    const form = el("form", "idea-form");
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      submitIdea();
    });

    const heading = el("h2", null, "Submit an idea");
    heading.id = "idea-title";
    const intro = el("p", "idea-intro", "Only the name is required. Committing the file on GitHub starts the scaffold.");
    form.append(heading, intro);

    const nameLabel = el("label", "idea-field");
    nameLabel.append(el("span", null, "Application name"));
    const nameInput = document.createElement("input");
    nameInput.type = "text";
    nameInput.required = true;
    nameInput.autocomplete = "off";
    nameInput.value = draft.name || "";
    inputs.name = nameInput;
    nameInput.addEventListener("input", () => {
      saveDraft();
      render();
    });
    nameLabel.append(nameInput);
    form.append(nameLabel);

    FIELDS.forEach((field) => {
      if (field.key === "notes") return;
      const label = el("label", "idea-field");
      label.append(el("span", null, field.heading));
      label.append(fieldControl(field, draft[field.key]));
      form.append(label);
    });

    const categories = el("fieldset", "idea-categories");
    categories.append(el("legend", null, "Categories"));
    categoryBox = el("div", "idea-checks");
    categories.append(categoryBox);
    const otherLabel = el("label", "idea-field");
    otherLabel.append(el("span", null, "Other categories (comma separated)"));
    otherInput = document.createElement("input");
    otherInput.type = "text";
    otherInput.autocomplete = "off";
    otherInput.value = draft.other || "";
    otherInput.addEventListener("input", () => {
      saveDraft();
      render();
    });
    otherLabel.append(otherInput);
    categories.append(otherLabel);
    form.append(categories);

    const notesField = FIELDS.find((field) => field.key === "notes");
    const notesLabel = el("label", "idea-field");
    notesLabel.append(el("span", null, notesField.heading));
    notesLabel.append(fieldControl(notesField, draft.notes));
    form.append(notesLabel);

    fileLine = el("p", "idea-file");
    warning = el("p", "idea-warn");
    warning.hidden = true;
    warning.setAttribute("role", "status");
    tooLong = el("p", "idea-long", "Too long for a link — use Copy Markdown and paste it into GitHub");
    tooLong.hidden = true;

    const previewLabel = el("label", "idea-field");
    previewLabel.append(el("span", null, "Preview"));
    preview = document.createElement("textarea");
    preview.className = "idea-preview";
    preview.rows = 8;
    preview.readOnly = true;
    preview.spellcheck = false;
    previewLabel.append(preview);

    note = el("p", "idea-note");
    note.hidden = true;

    const actions = el("div", "idea-actions");
    submitButton = el("button", "idea-primary", "Open in GitHub to submit");
    submitButton.type = "submit";
    copyButton = el("button", "idea-secondary", "Copy Markdown");
    copyButton.type = "button";
    copyButton.addEventListener("click", copyMarkdown);
    const cancel = el("button", "idea-secondary", "Cancel");
    cancel.type = "button";
    cancel.addEventListener("click", () => dialog.close());
    actions.append(submitButton, copyButton, cancel);

    form.append(fileLine, warning, tooLong, previewLabel, note, actions);
    dialog.replaceChildren(form);
    renderCategories();
    render();
  }

  openButton.addEventListener("click", () => {
    note.hidden = true;
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    inputs.name.focus();
  });

  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });

  dialog.addEventListener("close", () => {
    note.hidden = true;
  });

  build();

  fetch("apps.json")
    .then((response) => {
      if (!response.ok) throw new Error(String(response.status));
      return response.json();
    })
    .then((catalog) => {
      apps = Array.isArray(catalog.apps) ? catalog.apps : [];
      renderCategories();
      render();
    })
    .catch(() => {
      apps = [];
    });
})();
