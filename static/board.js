const get = id => document.getElementById(id);
const taskForm = get("task-form");
const projectForm = get("project-form");
const taskDialog = get("task-dialog");
const projectDialog = get("project-dialog");
const statuses = { todo: "К выполнению", doing: "В работе", done: "Готово" };
let catalog, tasks = [], projectId, socket, editing, boardRequest = 0, historyRequest = 0;

async function api(url, method = "GET", data) {
  const response = await fetch(url, {
    method,
    headers: data ? { "Content-Type": "application/json" } : {},
    body: data ? JSON.stringify(data) : undefined
  });
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(typeof result.detail === "string" ? result.detail : "Проверьте заполнение полей.");
    error.status = response.status;
    throw error;
  }
  return result;
}

const taskUrl = id => "/api/projects/" + id + "/tasks";
const options = (select, items) => select.replaceChildren(...items.map(item => new Option(item.name, item.id)));
function report(error) { get("notice").textContent = error.message || "Не удалось связаться с сервером."; }

function render() {
  const query = get("search").value.trim().toLocaleLowerCase("ru");
  const member = get("filter-member").value;
  const priority = get("filter-priority").value;
  const visible = tasks.filter(task =>
    (!member || task.assignee === Number(member)) && (!priority || task.priority === priority)
    && (task.title + " " + task.description).toLocaleLowerCase("ru").includes(query));
  get("board").replaceChildren(...Object.entries(statuses).map(([status, name]) => {
    const column = document.createElement("section");
    column.className = "column";
    column.dataset.status = status;
    const heading = document.createElement("h2");
    const list = visible.filter(task => task.status === status);
    heading.textContent = name + " · " + list.length;
    column.append(heading);
    for (const task of list) {
      const button = document.createElement("button");
      button.className = "card";
      button.textContent = task.title;
      const meta = document.createElement("small");
      meta.textContent = "#" + task.id + " · " + catalog.members.find(m => m.id === task.assignee).name
        + (task.priority === "high" ? " · Высокий приоритет" : "");
      button.append(meta);
      button.onclick = () => openTask(task);
      column.append(button);
    }
    if (!list.length) {
      const empty = document.createElement("p");
      empty.className = "hint";
      empty.textContent = "Нет задач";
      column.append(empty);
    }
    return column;
  }));
}

async function refresh(id = projectId) {
  if (id !== projectId) return;
  const request = ++boardRequest;
  const next = await api(taskUrl(id));
  if (id !== projectId || request !== boardRequest) return;
  tasks = next;
  render();
  if (editing && taskDialog.open) {
    const current = tasks.find(task => task.id === editing.id);
    if (current && current.version !== editing.version) {
      get("task-error").textContent = "Задача изменилась. Откройте карточку заново перед сохранением.";
      loadHistory(editing).catch(report);
    }
  }
}

function connect(id) {
  if (id !== projectId) return;
  const scheme = location.protocol === "https:" ? "wss:" : "ws:";
  const current = new WebSocket(scheme + "//" + location.host + "/ws/" + id);
  socket = current;
  current.onmessage = event => {
    if (socket !== current) return;
    if (JSON.parse(event.data).type === "board.ready") get("connection").textContent = "Синхронизация активна";
    refresh(id).catch(report);
  };
  current.onclose = () => {
    if (socket !== current) return;
    get("connection").textContent = "Переподключение…";
    setTimeout(() => { if (socket === current) connect(id); }, 1000);
  };
}

function selectProject(id) {
  taskDialog.close();
  projectId = id;
  get("project").value = id;
  get("project-name").textContent = catalog.projects.find(project => project.id === id).name;
  get("connection").textContent = "Подключение…";
  get("notice").textContent = "";
  tasks = [];
  render();
  socket?.close();
  connect(id);
  refresh(id).catch(report);
}

async function loadHistory(task) {
  const request = ++historyRequest;
  const history = await api(taskUrl(task.project_id) + "/" + task.id + "/history");
  if (request !== historyRequest || editing?.id !== task.id || projectId !== task.project_id || !taskDialog.open) return;
  get("history").replaceChildren(...history.map(event => {
    const item = document.createElement("li");
    item.textContent = event.name + " — " + event.detail;
    const date = document.createElement("small");
    date.textContent = new Date(event.occurred_at).toLocaleString("ru-RU");
    item.append(date);
    return item;
  }));
}

function openTask(task) {
  editing = task;
  taskForm.reset();
  get("task-heading").textContent = task ? "Задача #" + task.id : "Новая задача";
  get("task-error").textContent = "";
  get("history").replaceChildren();
  get("history-block").hidden = !task;
  taskForm.elements.assignee.value = get("actor").value;
  if (task) {
    for (const name of ["title", "description", "status", "priority", "assignee"]) {
      taskForm.elements[name].value = task[name];
    }
  }
  taskDialog.showModal();
  if (task) loadHistory(task).catch(error => { get("task-error").textContent = error.message; });
}

taskForm.onsubmit = async event => {
  event.preventDefault();
  const id = projectId;
  const task = editing;
  const data = Object.fromEntries(new FormData(taskForm));
  data.actor = Number(get("actor").value);
  data.assignee = Number(data.assignee);
  if (task) data.version = task.version;
  get("save-task").disabled = true;
  try {
    await api(taskUrl(id) + (task ? "/" + task.id : ""), task ? "PUT" : "POST", data);
    if (id === projectId && editing === task) taskDialog.close();
    await refresh(id);
  } catch (error) {
    if (taskDialog.open && id === projectId && editing === task) get("task-error").textContent = error.message;
    else report(error);
  } finally { get("save-task").disabled = false; }
};

projectForm.onsubmit = async event => {
  event.preventDefault();
  const submit = projectForm.querySelector("button");
  submit.disabled = true;
  try {
    const project = await api("/api/projects", "POST", Object.fromEntries(new FormData(projectForm)));
    catalog.projects.push(project);
    options(get("project"), catalog.projects);
    projectDialog.close();
    selectProject(project.id);
  } catch (error) { get("project-error").textContent = error.message; }
  finally { submit.disabled = false; }
};

async function initialize() {
  catalog = await api("/api/catalog");
  options(get("project"), catalog.projects);
  options(get("actor"), catalog.members);
  options(taskForm.elements.assignee, catalog.members);
  options(get("filter-member"), [{ id: "", name: "Все исполнители" }, ...catalog.members]);
  get("project").onchange = event => selectProject(Number(event.target.value));
  for (const id of ["search", "filter-member", "filter-priority"]) get(id).oninput = render;
  get("new-task").onclick = () => openTask(null);
  get("close-task").onclick = () => taskDialog.close();
  get("new-project").onclick = () => {
    projectForm.reset();
    get("project-error").textContent = "";
    projectDialog.showModal();
  };
  get("close-project").onclick = () => projectDialog.close();
  selectProject(catalog.projects[0].id);
}
initialize().catch(report);
