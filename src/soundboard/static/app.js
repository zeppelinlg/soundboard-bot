// Interface du soundboard. Aucun texte venu du serveur ne passe par innerHTML.

const $ = (id) => document.getElementById(id);
const REFRESH_MS = 4000;

const ICONS = {
  preview: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 14v-2a8 8 0 0 1 16 0v2"/><rect x="2.5" y="14" width="5" height="7" rx="2"/><rect x="16.5" y="14" width="5" height="7" rx="2"/></svg>',
  halt: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>',
  edit: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M13.5 6.5l4 4"/></svg>',
  remove: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/></svg>',
};

let state = null;
let renderedKey = "";
let editingId = null;
let deletingId = null;
let droppedFile = null;
const player = new Audio();
let previewId = null;

// --- réseau ---------------------------------------------------------------------------

async function api(method, url, body) {
  const options = { method, headers: { "X-Requested-With": "soundboard" } };
  if (body instanceof FormData) {
    options.body = body;
  } else if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(url, options);
  } catch {
    throw new Error("Serveur injoignable.");
  }
  if (response.status === 401) {
    location.reload();
    throw new Error("Session expirée.");
  }
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `Erreur ${response.status}`);
  return data;
}

async function refresh() {
  try {
    state = await api("GET", "/api/state");
    render();
  } catch {
    // erreur passagère : la prochaine actualisation réessaiera
  }
}

// --- affichage ------------------------------------------------------------------------

function toast(message, isError = false) {
  const node = document.createElement("div");
  node.className = isError ? "toast error" : "toast";
  node.textContent = message;
  $("toasts").append(node);
  setTimeout(() => node.remove(), isError ? 6000 : 3000);
}

function duration(ms) {
  const total = Math.max(1, Math.round(ms / 1000));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

function fold(text) {
  return text.normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase();
}

function visibleSounds() {
  const query = fold($("search").value.trim());
  const sort = $("sort").value;
  const sounds = state.sounds.filter(
    (s) => !query || fold(s.name).includes(query) || fold(s.trigger).includes(query),
  );
  if (sort === "recent") sounds.sort((a, b) => b.created_at.localeCompare(a.created_at));
  if (sort === "plays") sounds.sort((a, b) => b.play_count - a.play_count);
  return sounds;
}

function iconButton(action, label, soundId) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "icon";
  button.dataset.action = action;
  button.dataset.id = soundId;
  button.setAttribute("aria-label", label);
  button.title = label;
  button.innerHTML = ICONS[action];
  return button;
}

function card(sound) {
  const node = document.createElement("article");
  node.className = "card";
  node.dataset.id = sound.id;

  const play = document.createElement("button");
  play.type = "button";
  play.className = "card-play";
  play.dataset.action = "play";
  play.dataset.id = sound.id;

  const name = document.createElement("span");
  name.className = "card-name";
  name.textContent = sound.name;

  const trigger = document.createElement("span");
  trigger.className = "card-trigger";
  const word = document.createElement("kbd");
  word.textContent = sound.trigger;
  trigger.append(word);
  if (sound.match_mode === "contains") trigger.append(" même dans une phrase");
  if (sound.discreet) trigger.append(" · discret");

  const meta = document.createElement("span");
  meta.className = "card-meta";
  const plays = sound.play_count === 0 ? "jamais joué" : `joué ${sound.play_count} fois`;
  meta.textContent = `${duration(sound.duration_ms)} · ${plays} · par ${sound.uploader_name}`;

  play.append(name, trigger, meta);

  const actions = document.createElement("div");
  actions.className = "card-actions";
  actions.append(
    iconButton("preview", `Écouter « ${sound.name} » ici`, sound.id),
    iconButton("edit", `Modifier « ${sound.name} »`, sound.id),
    iconButton("remove", `Supprimer « ${sound.name} »`, sound.id),
  );
  node.append(play, actions);
  return node;
}

function render() {
  $("user-name").textContent = state.user.name;

  const bot = state.bot;
  const status = $("bot-status");
  status.classList.toggle("online", bot.ready);
  status.textContent = bot.ready
    ? `${bot.name} est en ligne${bot.guilds.length ? ` sur ${bot.guilds.join(", ")}` : ""}`
    : "Le bot est hors ligne";

  const banner = $("voice-banner");
  banner.classList.toggle("live", Boolean(state.voice));
  if (state.voice) {
    banner.textContent = `Tu es dans « ${state.voice.channel} » (${state.voice.guild}) : clique sur un son pour le jouer dans le salon.`;
  } else if (bot.ready) {
    banner.textContent = "Tu n'es dans aucun salon vocal : un clic joue le son ici, dans ton navigateur. Sur Discord, tape le mot déclencheur depuis un salon vocal.";
  } else {
    banner.textContent = "Le bot n'est pas connecté à Discord : tu peux gérer les sons et les écouter ici.";
  }
  $("stop").hidden = !state.voice;

  const sounds = visibleSounds();
  const key = JSON.stringify(sounds);
  if (key !== renderedKey) {
    renderedKey = key;
    $("grid").replaceChildren(...sounds.map(card));
    markPreview();
  }
  const empty = $("empty");
  empty.hidden = sounds.length > 0;
  empty.textContent = state.sounds.length
    ? "Aucun son ne correspond à cette recherche."
    : "Aucun son pour l'instant. Ajoute le premier !";
}

// --- écoute dans le navigateur ----------------------------------------------------------

function markPreview() {
  for (const button of document.querySelectorAll('.icon[data-action="preview"]')) {
    const active = button.dataset.id === previewId;
    button.classList.toggle("active", active);
    button.innerHTML = active ? ICONS.halt : ICONS.preview;
    button.closest(".card").classList.toggle("playing", active);
  }
}

function preview(soundId) {
  if (previewId === soundId) {
    player.pause();
    previewId = null;
  } else {
    previewId = soundId;
    player.src = `/api/sounds/${soundId}/audio`;
    player.play().catch(() => {
      previewId = null;
      markPreview();
      toast("Lecture impossible dans ce navigateur.", true);
    });
  }
  markPreview();
}

player.addEventListener("ended", () => {
  previewId = null;
  markPreview();
});

// --- actions sur les sons ---------------------------------------------------------------

async function playOnDiscord(soundId) {
  if (!state.voice) {
    preview(soundId);
    return;
  }
  try {
    await api("POST", `/api/sounds/${soundId}/play`);
    refresh();
  } catch (error) {
    toast(error.message, true);
  }
}

function openDialog(sound, file) {
  editingId = sound ? sound.id : null;
  droppedFile = file || null;
  $("sound-form").reset();
  $("form-error").hidden = true;
  $("sound-dialog-title").textContent = sound ? "Modifier le son" : "Ajouter un son";
  $("submit").textContent = sound ? "Enregistrer" : "Ajouter";
  $("file-field").hidden = Boolean(sound);
  const megabytes = Math.round(state.limits.max_upload_bytes / 1024 / 1024);
  $("file-hint").textContent = `${state.limits.max_duration_s} s et ${megabytes} Mo au plus`;
  $("discreet-field").hidden = !state.can_mark_discreet;
  $("discreet").checked = Boolean(sound && sound.discreet);
  if (sound) {
    $("name").value = sound.name;
    $("trigger").value = sound.trigger;
    document.querySelector(`input[name="mode"][value="${sound.match_mode}"]`).checked = true;
  }
  showFile(droppedFile);
  $("sound-dialog").showModal();
  (sound ? $("name") : droppedFile ? $("trigger") : $("file")).focus();
}

function showFile(file) {
  $("file-field").classList.toggle("filled", Boolean(file));
  $("file-label").textContent = file ? file.name : "Choisis un fichier audio, ou dépose-le ici";
  if (file && !$("name").value) {
    $("name").value = file.name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ").trim().slice(0, 60);
  }
}

function formError(message) {
  $("form-error").textContent = message;
  $("form-error").hidden = false;
}

async function submitSound(event) {
  event.preventDefault();
  const name = $("name").value.trim();
  const trigger = $("trigger").value.trim();
  const mode = document.querySelector('input[name="mode"]:checked').value;
  const file = droppedFile || $("file").files[0];
  if (!editingId && !file) return formError("Choisis un fichier audio.");
  if (!name) return formError("Donne un nom au son.");
  if (!trigger) return formError("Choisis un mot déclencheur.");
  if (file && file.size > state.limits.max_upload_bytes) {
    return formError(`Fichier trop lourd : ${Math.round(state.limits.max_upload_bytes / 1024 / 1024)} Mo au plus.`);
  }

  const submit = $("submit");
  const label = submit.textContent;
  submit.disabled = true;
  submit.textContent = editingId ? "Enregistrement…" : "Envoi et conversion…";
  try {
    if (editingId) {
      const changes = { name, trigger, match_mode: mode };
      if (state.can_mark_discreet) changes.discreet = $("discreet").checked;
      await api("PATCH", `/api/sounds/${editingId}`, changes);
      toast("Son modifié.");
    } else {
      const form = new FormData();
      form.append("name", name);
      form.append("trigger", trigger);
      form.append("match_mode", mode);
      if (state.can_mark_discreet && $("discreet").checked) form.append("discreet", "1");
      form.append("file", file);
      await api("POST", "/api/sounds", form);
      toast(`« ${name} » est prêt : tape « ${trigger} » sur Discord.`);
    }
    $("sound-dialog").close();
    await refresh();
  } catch (error) {
    formError(error.message);
  } finally {
    submit.disabled = false;
    submit.textContent = label;
  }
}

async function confirmDelete(event) {
  event.preventDefault();
  $("delete-dialog").close();
  try {
    await api("DELETE", `/api/sounds/${deletingId}`);
    toast("Son supprimé.");
    await refresh();
  } catch (error) {
    toast(error.message, true);
  }
}

// --- branchements -----------------------------------------------------------------------

$("grid").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const sound = state.sounds.find((s) => s.id === button.dataset.id);
  if (!sound) return;
  if (button.dataset.action === "play") playOnDiscord(sound.id);
  if (button.dataset.action === "preview") preview(sound.id);
  if (button.dataset.action === "edit") openDialog(sound);
  if (button.dataset.action === "remove") {
    deletingId = sound.id;
    $("delete-text").textContent = `« ${sound.name} » (mot « ${sound.trigger} ») sera supprimé pour tout le monde.`;
    $("delete-dialog").showModal();
  }
});

$("add").addEventListener("click", () => openDialog(null));
$("cancel").addEventListener("click", () => $("sound-dialog").close());
$("delete-cancel").addEventListener("click", () => $("delete-dialog").close());
$("sound-form").addEventListener("submit", submitSound);
$("delete-form").addEventListener("submit", confirmDelete);
$("file").addEventListener("change", () => {
  droppedFile = null;
  showFile($("file").files[0]);
});
$("search").addEventListener("input", render);
$("sort").addEventListener("change", render);

$("stop").addEventListener("click", async () => {
  try {
    const result = await api("POST", "/api/stop");
    toast(result.stopped ? "Son coupé." : "Rien n'est en cours de lecture.");
  } catch (error) {
    toast(error.message, true);
  }
});

$("logout").addEventListener("click", async () => {
  await api("POST", "/api/logout").catch(() => {});
  location.reload();
});

// Glisser-déposer un fichier n'importe où sur la page ouvre le formulaire d'ajout.
let dragDepth = 0;
const hasFiles = (event) => [...(event.dataTransfer?.types || [])].includes("Files");
addEventListener("dragenter", (event) => {
  if (!hasFiles(event)) return;
  dragDepth += 1;
  $("dropzone").hidden = false;
});
addEventListener("dragleave", (event) => {
  if (!hasFiles(event)) return;
  dragDepth -= 1;
  if (dragDepth <= 0) $("dropzone").hidden = true;
});
addEventListener("dragover", (event) => {
  if (hasFiles(event)) event.preventDefault();
});
addEventListener("drop", (event) => {
  if (!hasFiles(event)) return;
  event.preventDefault();
  dragDepth = 0;
  $("dropzone").hidden = true;
  const file = event.dataTransfer.files[0];
  if (!file || !state) return;
  if ($("sound-dialog").open) {
    if (editingId) return;
    droppedFile = file;
    showFile(file);
  } else {
    openDialog(null, file);
  }
});

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) refresh();
});
setInterval(() => {
  if (!document.hidden) refresh();
}, REFRESH_MS);
refresh();
