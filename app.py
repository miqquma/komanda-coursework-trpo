import asyncio
import os
import sqlite3
from contextlib import contextmanager, asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parent
DATABASE = Path(os.getenv("KOMANDA_DB", ROOT / "komanda.sqlite3"))


@contextmanager
def database():
    connection = sqlite3.connect(DATABASE)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize():
    with database() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS projects(id INTEGER PRIMARY KEY, name TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS members(id INTEGER PRIMARY KEY, name TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS tasks(
            id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects,
            title TEXT NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL
              CHECK(status IN ('todo','doing','done')),
            priority TEXT NOT NULL CHECK(priority IN ('normal','high')),
            assignee INTEGER NOT NULL REFERENCES members,
            version INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS events(
            id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES tasks,
            actor INTEGER NOT NULL REFERENCES members, detail TEXT NOT NULL,
            occurred_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        );
        """)
        if db.execute("SELECT COUNT(*) FROM projects").fetchone()[0]:
            return
        db.executemany("INSERT INTO members(name) VALUES (?)", [("Михаил К.",), ("Анна П.",), ("Ирина Л.",)])
        db.execute("INSERT INTO projects(name) VALUES (?)", ("Учебный проект",))
        seed = [
            ("Собрать требования к проекту", "Уточнить сценарии работы с доской и ограничения первой версии.", "todo", "high", 1),
            ("Подготовить структуру отчёта", "Согласовать порядок разделов пояснительной записки.", "todo", "normal", 2),
            ("Сверстать экран доски задач", "Проверить колонки и карточки при разном количестве задач.", "doing", "normal", 1),
            ("Спроектировать таблицы задач", "Определить связи между проектом, задачей и участниками.", "doing", "high", 3),
            ("Создать репозиторий проекта", "Добавить инструкцию по запуску и каталог со скриншотами.", "done", "normal", 2),
        ]
        for row in seed:
            cursor = db.execute("INSERT INTO tasks(project_id,title,description,status,priority,assignee) VALUES (1,?,?,?,?,?)", row)
            db.execute("INSERT INTO events(task_id,actor,detail) VALUES (?,?,?)", (cursor.lastrowid, row[-1], "Создана задача"))


@asynccontextmanager
async def lifespan(app):
    await asyncio.to_thread(initialize)
    yield


app = FastAPI(title="Команда", lifespan=lifespan)
listeners: dict[int, set[asyncio.Queue]] = {}
STATUS = {"todo": "К выполнению", "doing": "В работе", "done": "Готово"}


class Input(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class Project(Input):
    name: str = Field(min_length=1, max_length=80)


class Task(Input):
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    status: Literal["todo", "doing", "done"] = "todo"
    priority: Literal["normal", "high"] = "normal"
    assignee: int = Field(gt=0)
    actor: int = Field(gt=0)


class Edit(Task):
    version: int = Field(gt=0)


def rows(db, sql, args=()):
    return [dict(row) for row in db.execute(sql, args)]


def project_exists(project_id):
    with database() as db:
        return bool(db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone())


@app.get("/api/catalog")
def catalog():
    with database() as db:
        return {"projects": rows(db, "SELECT * FROM projects ORDER BY id"),
                "members": rows(db, "SELECT * FROM members ORDER BY id")}


@app.post("/api/projects", status_code=201)
def create_project(body: Project):
    with database() as db:
        pk = db.execute("INSERT INTO projects(name) VALUES (?)", (body.name,)).lastrowid
    return {"id": pk, "name": body.name}


@app.get("/api/projects/{project_id}/tasks")
def board(project_id: int):
    with database() as db:
        if not db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
            raise HTTPException(404, "Проект не найден")
        return rows(db, "SELECT * FROM tasks WHERE project_id=? ORDER BY id", (project_id,))


@app.get("/api/projects/{project_id}/tasks/{task_id}/history")
def history(project_id: int, task_id: int):
    with database() as db:
        if not db.execute("SELECT 1 FROM tasks WHERE id=? AND project_id=?", (task_id, project_id)).fetchone():
            raise HTTPException(404, "Задача не найдена")
        return rows(db, """SELECT events.id, members.name, detail, occurred_at
            FROM events JOIN members ON members.id=events.actor
            WHERE task_id=? ORDER BY events.id DESC""", (task_id,))


def save_task(project_id, body, task_id=None):
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
            raise HTTPException(404, "Проект не найден")
        for member in (body.assignee, body.actor):
            if not db.execute("SELECT 1 FROM members WHERE id=?", (member,)).fetchone():
                raise HTTPException(422, "Участник не найден")
        values = (body.title, body.description, body.status, body.priority, body.assignee)
        if task_id is None:
            task_id = db.execute("""INSERT INTO tasks(title,description,status,priority,assignee,project_id)
                                    VALUES (?,?,?,?,?,?)""", (*values, project_id)).lastrowid
            detail = "Создана задача"
        else:
            previous = db.execute("SELECT * FROM tasks WHERE id=? AND project_id=?", (task_id, project_id)).fetchone()
            if previous is None:
                raise HTTPException(404, "Задача не найдена")
            if previous["version"] != body.version:
                raise HTTPException(409, "Задача уже изменилась в другой вкладке")
            changed = []
            for key, label in [("title", "название"), ("description", "описание"),
                               ("priority", "приоритет"), ("assignee", "исполнитель")]:
                if previous[key] != getattr(body, key):
                    changed.append(label)
            if previous["status"] != body.status:
                changed.append(f"статус ({STATUS[previous['status']]} → {STATUS[body.status]})")
            if not changed:
                return dict(previous), False
            detail = "Изменено: " + ", ".join(changed)
            db.execute("""UPDATE tasks SET title=?,description=?,status=?,priority=?,assignee=?,version=version+1
                          WHERE id=?""", (*values, task_id))
        db.execute("INSERT INTO events(task_id,actor,detail) VALUES (?,?,?)", (task_id, body.actor, detail))
        return dict(db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()), True


async def mutate(project_id, body, task_id=None):
    task, changed = await asyncio.to_thread(save_task, project_id, body, task_id)
    if changed:
        for queue in listeners.get(project_id, ()):
            if queue.empty():
                queue.put_nowait({"type": "board.changed"})
    return task


@app.post("/api/projects/{project_id}/tasks", status_code=201)
async def create_task(project_id: int, body: Task):
    return await mutate(project_id, body)


@app.put("/api/projects/{project_id}/tasks/{task_id}")
async def edit_task(project_id: int, task_id: int, body: Edit):
    return await mutate(project_id, body, task_id)


@app.websocket("/ws/{project_id}")
async def subscribe(socket: WebSocket, project_id: int):
    if not await asyncio.to_thread(project_exists, project_id):
        await socket.close(code=1008)
        return
    await socket.accept()
    queue = asyncio.Queue(maxsize=1)
    group = listeners.setdefault(project_id, set())
    group.add(queue)

    async def read_until_disconnect():
        while await socket.receive_text() is not None:
            pass

    async def send_events():
        await socket.send_json({"type": "board.ready"})
        while True:
            await socket.send_json(await queue.get())

    workers = [asyncio.create_task(read_until_disconnect()), asyncio.create_task(send_events())]
    try:
        await asyncio.wait(workers, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for worker in workers:
            worker.cancel()
        results = await asyncio.gather(*workers, return_exceptions=True)
        group.discard(queue)
        if not group:
            listeners.pop(project_id, None)
        for result in results:
            if isinstance(result, Exception) and not isinstance(result, (WebSocketDisconnect, OSError)):
                raise result


app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="frontend")
