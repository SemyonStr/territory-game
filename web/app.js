"use strict";

const $ = (id) => document.getElementById(id);
const board = $("board");
const surveyInterval = 700;
const storedRoomKey = "territory-game-room";
const colorName = { B: "чёрные", R: "красные" };
const colorGenitive = { B: "чёрных", R: "красных" };
let state = null;
let session = null;
let requested = false;
let polling = false;
let cursor = [0, 0];
let knownRooms = "";
const roomParam = new URLSearchParams(location.search).get("room");
let invitedRoom = /^[0-9A-F]{6}$/.test(roomParam ?? "") ? roomParam : null;

for (let size = 4; size <= 20; size += 1) {
  $("size").add(new Option(`${size} × ${size}`, String(size), false, size === 8));
}

class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

async function api(path, body, token) {
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  const options = { headers };
  if (body !== undefined) {
    options.method = "POST";
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const controller = new AbortController();
  options.signal = controller.signal;
  const timeout = setTimeout(() => controller.abort(), 10000);
  try {
    const response = await fetch(`/api${path}`, options);
    const data = await response.json();
    if (!response.ok) throw new ApiError(data.error || "Произошла ошибка.", response.status);
    return data;
  } finally {
    clearTimeout(timeout);
  }
}

function report(error) {
  $("feedback").textContent = error instanceof ApiError ? error.message : "Связь прервалась. Проверь соединение с сервером.";
}

function svgElement(name, attributes) {
  const element = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  return element;
}

function boardSize() {
  return state?.game.size ?? Number($("size").value);
}

function canPlay() {
  return state && !state.waiting && !state.game.finished && (state.seat === "local" || state.seat === state.game.turn);
}

function drawBoard() {
  const size = boardSize();
  const game = state?.game;
  const positionString = (points) => points.map(([x, y]) => `${x},${y}`).join(" ");
  const content = document.createDocumentFragment();
  board.setAttribute("viewBox", `-0.5 -0.5 ${size + 1} ${size + 1}`);
  board.dataset.active = String(Boolean(canPlay()));

  for (const { vertices, color } of game?.territories ?? []) {
    content.append(svgElement("polygon", { points: positionString(vertices), class: `territory-shape ${color}` }));
  }
  for (let i = 0; i <= size; i += 1) {
    content.append(svgElement("line", { x1: i, y1: 0, x2: i, y2: size, class: "grid-line" }));
    content.append(svgElement("line", { x1: 0, y1: i, x2: size, y2: i, class: "grid-line" }));
    for (let j = 0; j <= size; j += 1) {
      content.append(svgElement("circle", { cx: i, cy: j, r: .042, class: "intersection" }));
    }
  }
  if (game?.path.length > 1) {
    content.append(svgElement("polyline", { points: positionString(game.path), class: "draft" }));
  }
  for (const [x, y, color] of game?.points ?? []) {
    content.append(svgElement("circle", { cx: x, cy: y, r: .135, class: `player-dot ${color}` }));
  }
  if (game?.path.length) {
    const [x, y] = game.path[0];
    content.append(svgElement("circle", { cx: x, cy: y, r: .24, class: "draft-start" }));
  }
  if (canPlay()) {
    content.append(svgElement("circle", { cx: cursor[0], cy: cursor[1], r: .3, class: "keyboard-cursor" }));
  }
  board.replaceChildren(content);
}

function render() {
  const size = boardSize();
  const game = state?.game;
  $("field-label").textContent = `Поле ${size} × ${size}`;
  $("room-label").textContent = state?.mode === "network" ? `Комната ${state.id}` : "";
  $("lobby").hidden = Boolean(state);
  $("match").hidden = !state;
  $("leave").hidden = !state;
  $("join-invite").hidden = !invitedRoom || Boolean(session);
  $("join-invite").disabled = requested;
  $("join-invite").textContent = invitedRoom ? `Войти в комнату ${invitedRoom}` : "";
  $("board-caption").hidden = Boolean(state && !state.waiting);
  $("board-caption").textContent = state?.waiting ? "Ждём второго игрока" : "Выбери режим игры";
  drawBoard();
  if (!state) return;

  const network = state.mode === "network";
  $("seat").hidden = !network;
  $("seat").textContent = network ? `Ты играешь за ${colorGenitive[state.seat]}` : "";
  $("turn").textContent = state.waiting ? "Ожидание игрока" : game.finished ? (
    game.winner === "draw" ? "Ничья" : `Победа ${colorGenitive[game.winner]}`
  ) : `${game.extra_turn ? "Дополнительный ход" : "Ход"} ${colorGenitive[game.turn]}`;
  $("turn").dataset.color = !state.waiting && !game.finished ? game.turn : "";

  let instruction = "Нажми на свободное пересечение или начни стену от своей точки.";
  if (state.waiting) instruction = "Отправь ссылку второму игроку.";
  else if (game.message) instruction = game.message;
  else if (!canPlay()) instruction = "Дождись хода соперника.";
  else if (game.path.length === 1 && game.pending_point) instruction = "Нажми на точку ещё раз для передачи хода или выбери соседнюю точку своего цвета.";
  else if (game.path.length) instruction = "Выбирай соседние точки своего цвета. Чтобы замкнуть стену, нажми на начальную точку.";
  $("instruction").textContent = instruction;
  $("invite").hidden = !state.invite;
  if (state.invite) $("invite-url").value = new URL(state.invite, location.origin).href;
  $("score-black").textContent = (game.scores.B / 2).toLocaleString("ru-RU");
  $("score-red").textContent = (game.scores.R / 2).toLocaleString("ru-RU");
  const totalScore = game.scores.B + game.scores.R;
  const blackPercent = totalScore === 0 ? 50 : (game.scores.B / totalScore) * 100;
  document.querySelector(".score-bar-black").style.width = `${blackPercent}%`;
  document.querySelector(".score-bar-red").style.width = `${100 - blackPercent}%`;
  $("match-actions").hidden = state.waiting || game.finished;
  $("cancel").disabled = !canPlay() || !game.path.length || requested;
  $("offer").disabled = Boolean(game.finish_offer) || requested;
  $("finish-offer").hidden = !game.finish_offer;

  if (game.finish_offer) {
    const canRespond = !network || state.seat !== game.finish_offer;
    $("offer-text").textContent = canRespond
      ? `Предложение ${colorGenitive[game.finish_offer]} завершить партию.`
      : "Предложение отправлено. Ждём ответа соперника.";
    $("accept").hidden = !canRespond;
    $("decline").hidden = !canRespond;
    $("accept").disabled = requested;
    $("decline").disabled = requested;
  }
}

function activate(data) {
  session = { id: data.id, token: data.token };
  try { sessionStorage.setItem(storedRoomKey, JSON.stringify(session)); } catch { /* Storage can be disabled. */ }
  if (invitedRoom) {
    invitedRoom = null;
    history.replaceState(null, "", "/");
  }
  state = data;
  cursor = [0, 0];
  render();
}

function applyState(data) {
  if (session?.id !== data.id || (state && state.version >= data.version)) return;
  state = data;
  render();
}

async function act(action, details = {}) {
  if (!session || requested) return;
  requested = true;
  $("feedback").textContent = "";
  const { id, token } = session;
  try {
    applyState(await api(`/rooms/${id}/action`, { action, ...details }, token));
  } catch (error) {
    report(error);
  } finally {
    requested = false;
    render();
  }
}

async function createOrJoin(path, body) {
  if (requested) return;
  requested = true;
  $("feedback").textContent = "";
  try {
    activate(await api(path, body));
  } catch (error) {
    report(error);
  } finally {
    requested = false;
    render();
  }
}

function renderRooms(rooms) {
  const serialized = JSON.stringify(rooms);
  if (knownRooms === serialized) return;
  knownRooms = serialized;
  if (!rooms.length) {
    const empty = document.createElement("p");
    empty.textContent = "Пока нет комнат, которые ждут игрока.";
    $("rooms").replaceChildren(empty);
    return;
  }
  const list = rooms.map(({ id, size }) => {
    const row = document.createElement("div");
    row.className = "room-row";
    const label = document.createElement("span");
    label.textContent = `${id} · ${size} × ${size}`;
    const button = document.createElement("button");
    button.className = "secondary";
    button.textContent = "Войти";
    button.addEventListener("click", () => createOrJoin(`/rooms/${id}/join`, {}));
    row.append(label, button);
    return row;
  });
  $("rooms").replaceChildren(...list);
}

function exitRoom() {
  session = null;
  state = null;
  knownRooms = "";
  try { sessionStorage.removeItem(storedRoomKey); } catch { /* Storage can be disabled. */ }
  render();
}

async function poll() {
  if (polling || requested) return;
  polling = true;
  const activeSession = session;
  try {
    if (activeSession) {
      const { id, token } = activeSession;
      applyState(await api(`/rooms/${id}`, undefined, token));
    } else {
      const result = await api("/rooms");
      if (!session) renderRooms(result.rooms);
    }
  } catch (error) {
    if (session === activeSession) {
      if (session && [403, 404].includes(error.status)) exitRoom();
      report(error);
    }
  } finally {
    polling = false;
  }
}

board.addEventListener("click", (event) => {
  if (!canPlay()) return;
  const clicked = board.createSVGPoint();
  clicked.x = event.clientX;
  clicked.y = event.clientY;
  const { x, y } = clicked.matrixTransform(board.getScreenCTM().inverse());
  const rounded = [Math.round(x), Math.round(y)];
  if (!rounded.every((value) => value >= 0 && value <= boardSize())) return;
  cursor = rounded;
  act("click", { x: cursor[0], y: cursor[1] });
});

board.addEventListener("keydown", (event) => {
  if (!canPlay()) return;
  const movement = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
  if (event.key in movement) {
    event.preventDefault();
    cursor = cursor.map((position, axis) => Math.max(0, Math.min(boardSize(), position + movement[event.key][axis])));
    drawBoard();
  } else if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    act("click", { x: cursor[0], y: cursor[1] });
  } else if (event.key === "Escape") {
    act("cancel");
  }
});

$("size").addEventListener("change", render);
$("create-local").addEventListener("click", () => createOrJoin("/rooms", { mode: "local", size: boardSize() }));
$("create-network").addEventListener("click", () => createOrJoin("/rooms", { mode: "network", size: boardSize() }));
$("join-invite").addEventListener("click", () => createOrJoin(`/rooms/${invitedRoom}/join`, {}));
$("copy-invite").addEventListener("click", async () => {
  const field = $("invite-url");
  try {
    if (navigator.clipboard) {
      await navigator.clipboard.writeText(field.value);
    } else {
      field.select();
      if (!document.execCommand("copy")) throw new Error("Clipboard unavailable");
    }
    $("feedback").textContent = "Ссылка скопирована.";
  } catch {
    field.select();
    $("feedback").textContent = "Скопируй выделенную ссылку через Ctrl+C или ⌘C.";
  }
});
for (const action of ["cancel", "offer", "accept", "decline"]) {
  $(action).addEventListener("click", () => act(action));
}
$("leave").addEventListener("click", async () => {
  if (!session || requested) return;
  const { id, token } = session;
  if (state.waiting || state.mode === "local") {
    try { await api(`/rooms/${id}/leave`, {}, token); } catch { /* A room can already be closed. */ }
  }
  exitRoom();
  $("feedback").textContent = "";
  poll();
});

try {
  session = JSON.parse(sessionStorage.getItem(storedRoomKey));
  if (invitedRoom && session?.id !== invitedRoom) session = null;
} catch {
  session = null;
}
render();
poll();
window.setInterval(poll, surveyInterval);
