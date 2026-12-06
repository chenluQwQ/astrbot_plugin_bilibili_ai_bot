"""「编号 → 一份数据」的 json（好感度、画像、里程碑……），存在 sqlite 的 ``keyed_json`` 表里，一行一个编号。

和 ``activity_log`` 一样同一个 sqlite 文件、单独一个连接；
打不开时退回原来的 json 文件读写，下次打得开再把这段时间的 json 合并进来。

``KeyedDoc`` 的读写和 ``JsonFile`` 一样（``read`` / ``write`` / ``update`` / ``locked``），用它的数据主人不用改：

- ``read()`` 拼回整份 dict（和原来读 json 一样，顺序也一样：改了的编号留在原位，新的排在最后）
- ``write()`` 只改变了的那几行：没变的不动，没了的删掉
- 合并旧 json：同一个编号以 json 里的为准（旧版本后来写的），json 里没有的编号保留
"""
from __future__ import annotations

import asyncio
import copy
import json
from astrbot.api import logger
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
import sqlite3
import threading
from typing import Any, Callable, Iterable

from .json_file import JsonFile
from .migration import Importer, MigrationRunner


CACHE_KIB = 512
_SQLITE_BUSY_TIMEOUT_MS = 5000
_GUARD_ENV_VAR = "BILIBOT_GUARD_SYNC_SQLITE_MAIN_THREAD"
_GUARD_MODE_OVERRIDE: str | None = None
_EXECUTOR_LOCK = threading.Lock()
_SQLITE_EXECUTOR: ThreadPoolExecutor | None = None


@contextmanager
def guard_main_thread_sync_sqlite(mode: str = "raise"):
    """开发/测试期上下文管理器：开启主线程事件循环同步 SQLite 守卫（off / warn / raise）。"""
    global _GUARD_MODE_OVERRIDE
    if mode not in ("off", "warn", "raise"):
        raise ValueError(f"unsupported main-thread SQLite guard mode: {mode!r}")
    previous = _GUARD_MODE_OVERRIDE
    _GUARD_MODE_OVERRIDE = mode
    try:
        yield
    finally:
        _GUARD_MODE_OVERRIDE = previous


def _check_main_thread_sync_sqlite(operation: str) -> None:
    """默认关闭（零运行时损耗）；开启时拦截运行中 asyncio 主线程的同步 SQLite 访问。"""
    mode = _GUARD_MODE_OVERRIDE
    if mode is None:
        raw = os.environ.get(_GUARD_ENV_VAR)
        if not raw:
            return
        mode = raw.strip().lower()
    if mode not in ("warn", "raise"):
        return
    if threading.current_thread() is not threading.main_thread():
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    message = (
        f"[BiliBot] 主事件循环线程同步执行 SQLite 操作（{operation}），"
        "请改用 aread/awrite/aupdate/adelete 或工作线程卸载"
    )
    if mode == "raise":
        raise RuntimeError(message)
    logger.warning(message)


def _get_sqlite_executor() -> ThreadPoolExecutor:
    """共享的轻量 SQLite 工作线程池，供异步路径卸载同步数据库读写。"""
    global _SQLITE_EXECUTOR
    with _EXECUTOR_LOCK:
        if _SQLITE_EXECUTOR is None:
            _SQLITE_EXECUTOR = ThreadPoolExecutor(
                max_workers=2, thread_name_prefix="bilibot-keyed-json"
            )
        return _SQLITE_EXECUTOR


def _configure_connection(conn: sqlite3.Connection) -> None:
    """启用 WAL 与有界 busy_timeout，避免跨连接锁等待演变为长时间阻塞。"""
    conn.execute(f"PRAGMA busy_timeout={_SQLITE_BUSY_TIMEOUT_MS}")
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.OperationalError:
        pass
    conn.execute(f"PRAGMA cache_size=-{CACHE_KIB}")

_DDL = (
    "CREATE TABLE IF NOT EXISTS keyed_json ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, key TEXT NOT NULL, data TEXT NOT NULL,"
    " UNIQUE (kind, key))",
)


def _create_table(conn: sqlite3.Connection) -> None:
    for statement in _DDL:
        conn.execute(statement)


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _rows(conn: sqlite3.Connection, kind: str) -> dict[str, str]:
    _check_main_thread_sync_sqlite(f"keyed_json.read:{kind}")
    # 按先来后到：和原来 json 里的顺序一样（按昵称找人只列前几个、同分排名都看这个）
    return {key: data for key, data in conn.execute("SELECT key, data FROM keyed_json WHERE kind=? ORDER BY id", (kind,))}


def _apply(conn: sqlite3.Connection, kind: str, new: dict, old: dict[str, str], *, drop_missing: bool) -> None:
    """把 ``new`` 写成 ``kind`` 的行：只写变了的；``drop_missing`` 时删掉 ``new`` 里没有的编号。"""
    _check_main_thread_sync_sqlite(f"keyed_json.write:{kind}")
    changed = []
    for key, value in new.items():
        text = _dump(value)
        if old.get(str(key)) != text:
            changed.append((kind, str(key), text))
    if changed:
        conn.executemany(
            "INSERT INTO keyed_json(kind, key, data) VALUES(?, ?, ?) "
            "ON CONFLICT(kind, key) DO UPDATE SET data=excluded.data",
            changed,
        )
    if drop_missing:
        keep = {str(key) for key in new}
        gone = [(kind, key) for key in old if key not in keep]
        if gone:
            conn.executemany("DELETE FROM keyed_json WHERE kind=? AND key=?", gone)


class _KeyedImporter(Importer):
    """一种一个导入器：一份 json 坏了只跳过这一种。根不是 dict 的当空的（数据主人本来也这么读）。"""

    def __init__(self, kind: str, filename: str):
        self.kind = kind
        self.module = f"keyed_json.{kind}"
        self.sources = (filename,)
        self.defaults = {filename: {}}

    def prepare(self, conn: sqlite3.Connection) -> None:
        _create_table(conn)

    def import_data(self, conn: sqlite3.Connection, data: dict[str, Any]) -> None:
        raw = data.get(self.sources[0])
        if isinstance(raw, dict):
            _apply(conn, self.kind, raw, _rows(conn, self.kind), drop_missing=False)

    def export_data(self, conn: sqlite3.Connection) -> dict[str, Any]:
        return {self.sources[0]: {key: json.loads(text) for key, text in _rows(conn, self.kind).items()}}


class KeyedDoc:
    """一份「编号 → 数据」。``conn`` 为空时就是原来的 json 文件。"""

    def __init__(self, kind: str, file: JsonFile, *, conn: sqlite3.Connection | None = None):
        self.kind = kind
        self._file = file
        self._conn = conn
        self._lock = threading.RLock()
        self._cache_loaded = False
        self._cache_data: dict[str, Any] = {}

    def _invalidate_cache(self) -> None:
        with self._lock:
            self._cache_loaded = False
            self._cache_data = {}

    def _warm_cache(self) -> None:
        if self._conn is None:
            return
        with self._lock:
            rows = _rows(self._conn, self.kind)
            self._cache_data = {key: json.loads(text) for key, text in rows.items()}
            self._cache_loaded = True

    @property
    def path(self) -> str:
        return self._file.path

    def read(self, default: Any = None) -> Any:
        if self._conn is None:
            return self._file.read(default)
        with self._lock:
            if not self._cache_loaded:
                rows = _rows(self._conn, self.kind)
                self._cache_data = {key: json.loads(text) for key, text in rows.items()}
                self._cache_loaded = True
            if not self._cache_data and default is not None and not isinstance(default, dict):
                return default
            return copy.deepcopy(self._cache_data)

    def write(self, data: Any) -> None:
        if self._conn is None:
            self._file.write(data)
            return
        if not isinstance(data, dict):
            logger.warning(f"[BiliBot] {self.kind} 要写的不是 dict（{type(data).__name__}），没写")
            return
        with self._lock:
            old_rows = _rows(self._conn, self.kind)
            _apply(self._conn, self.kind, data, old_rows, drop_missing=True)
            self._conn.commit()
            normalized = {str(k): copy.deepcopy(v) for k, v in data.items()}
            ordered: dict[str, Any] = {}
            for key in old_rows:
                if key in normalized:
                    ordered[key] = normalized[key]
            for key, value in normalized.items():
                if key not in ordered:
                    ordered[key] = value
            self._cache_data = ordered
            self._cache_loaded = True

    def locked(self):
        return self._file.locked() if self._conn is None else self._lock

    def update(self, change: Callable[[Any], Any], default: Any = None) -> Any:
        with self.locked():
            data = self.read(default)
            result = change(data)
            if result is None:
                result = data
            self.write(result)
            return result

    async def aread(self, default: Any = None) -> Any:
        """在专用线程执行器中异步读取，避免阻塞主事件循环。"""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_get_sqlite_executor(), self.read, default)

    async def awrite(self, data: Any) -> None:
        """在专用线程执行器中异步写入，避免阻塞主事件循环。"""
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(_get_sqlite_executor(), self.write, data)

    async def aupdate(self, change: Callable[[Any], Any], default: Any = None) -> Any:
        """在专用线程执行器中异步执行读-改-写事务。"""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_get_sqlite_executor(), self.update, change, default)


class KeyedDocs:
    """几份「编号 → 数据」。装配时先按 json 建好（各处拿到的就是这些对象），启动时 ``connect`` 接上 sqlite。

    ``kinds``：种类 → 旧文件名；每种挂成同名属性。
    """

    def __init__(self, data_dir: str, kinds: dict[str, str]):
        self._data_dir = data_dir
        self._kinds = dict(kinds)
        self._db_path = ""
        self._conn: sqlite3.Connection | None = None
        self._docs = {kind: KeyedDoc(kind, JsonFile(os.path.join(data_dir, name))) for kind, name in kinds.items()}
        for kind, doc in self._docs.items():
            setattr(self, kind, doc)

    @property
    def in_database(self) -> bool:
        return self._conn is not None

    def _importers(self) -> Iterable[_KeyedImporter]:
        return (_KeyedImporter(kind, name) for kind, name in self._kinds.items())

    def connect(self, db_path: str) -> None:
        """先把旧 json 合并进来（指纹没变就跳过），再把每份切到 sqlite。

        导入失败的那份照样切过去，原 json 不动、下次启动再试；sqlite 打不开就抛出，继续用 json。
        """
        report = MigrationRunner(db_path, self._data_dir).run(self._importers())
        for name in report.disabled_modules:
            logger.warning(f"[BiliBot] {name} 旧数据这次没导入（{report.results[name].reason}），新记录照常写进数据库")
        conn = sqlite3.connect(db_path, timeout=5.0, check_same_thread=False)
        _configure_connection(conn)
        _create_table(conn)
        conn.commit()
        self._conn, self._db_path = conn, db_path
        for doc in self._docs.values():
            doc._conn = conn
            doc._invalidate_cache()
            doc._warm_cache()

    def export_json(self) -> list[str]:
        """按旧格式写回各自的 json，返回写了哪些文件。手动用。"""
        if self._conn is None:
            return []
        runner = MigrationRunner(self._db_path, self._data_dir)
        return [path for importer in self._importers() for path in runner.export(importer)]

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
            for doc in self._docs.values():
                doc._conn = None
                doc._invalidate_cache()


# ---------------------------------------------------------------- 整份存一行的小状态

class _WholeImporter(Importer):
    """小状态：整份 json 存成 ``kind='state'``、``key=旧文件名`` 的一行；合并时 json 整份为准。"""

    def __init__(self, filename: str):
        self.module = f"keyed_json.state.{filename}"
        self.sources = (filename,)
        self.defaults = {filename: None}

    def prepare(self, conn: sqlite3.Connection) -> None:
        _create_table(conn)

    def import_data(self, conn: sqlite3.Connection, data: dict[str, Any]) -> None:
        raw = data.get(self.sources[0])
        if raw is not None:
            _apply(conn, "state", {self.sources[0]: raw}, _rows_of(conn, self.sources[0]), drop_missing=False)

    def export_data(self, conn: sqlite3.Connection) -> dict[str, Any]:
        text = _rows_of(conn, self.sources[0]).get(self.sources[0])
        return {} if text is None else {self.sources[0]: json.loads(text)}


def _rows_of(conn: sqlite3.Connection, filename: str) -> dict[str, str]:
    _check_main_thread_sync_sqlite(f"state.read:{filename}")
    row = conn.execute("SELECT data FROM keyed_json WHERE kind='state' AND key=?", (filename,)).fetchone()
    return {} if row is None else {filename: row[0]}


class WholeDoc:
    """一份整存整取的小状态（心情、日程、冷却……），读写同 ``JsonFile``，外加 ``delete``。"""

    def __init__(self, filename: str, file: JsonFile, *, conn: sqlite3.Connection | None = None):
        self.filename = filename
        self._file = file
        self._conn = conn
        self._lock = threading.RLock()
        self._cache_loaded = False
        self._cache_present = False
        self._cache_value: Any = None

    def _invalidate_cache(self) -> None:
        with self._lock:
            self._cache_loaded = False
            self._cache_present = False
            self._cache_value = None

    def _warm_cache(self) -> None:
        if self._conn is None:
            return
        with self._lock:
            text = _rows_of(self._conn, self.filename).get(self.filename)
            if text is None:
                self._cache_present = False
                self._cache_value = None
            else:
                self._cache_present = True
                self._cache_value = json.loads(text)
            self._cache_loaded = True

    @property
    def path(self) -> str:
        return self._file.path

    def read(self, default: Any = None) -> Any:
        if self._conn is None:
            return self._file.read(default)
        with self._lock:
            if not self._cache_loaded:
                text = _rows_of(self._conn, self.filename).get(self.filename)
                if text is None:
                    self._cache_present = False
                    self._cache_value = None
                else:
                    self._cache_present = True
                    self._cache_value = json.loads(text)
                self._cache_loaded = True
            if not self._cache_present:
                return {} if default is None else default
            return copy.deepcopy(self._cache_value)

    def write(self, data: Any) -> None:
        if self._conn is None:
            self._file.write(data)
            return
        with self._lock:
            _apply(self._conn, "state", {self.filename: data}, _rows_of(self._conn, self.filename), drop_missing=False)
            self._conn.commit()
            self._cache_present = True
            self._cache_value = copy.deepcopy(data)
            self._cache_loaded = True

    def delete(self) -> None:
        """删掉这份（WebUI 改了日程配置、手动重新生成时用：下次读到空的就重新生成）。"""
        if self._conn is None:
            try:
                os.remove(self.path)
            except FileNotFoundError:
                pass
            return
        with self._lock:
            _check_main_thread_sync_sqlite(f"state.delete:{self.filename}")
            self._conn.execute("DELETE FROM keyed_json WHERE kind='state' AND key=?", (self.filename,))
            self._conn.commit()
            self._cache_present = False
            self._cache_value = None
            self._cache_loaded = True

    def locked(self):
        return self._file.locked() if self._conn is None else self._lock

    def update(self, change: Callable[[Any], Any], default: Any = None) -> Any:
        with self.locked():
            data = self.read(default)
            result = change(data)
            if result is None:
                result = data
            self.write(result)
            return result

    async def aread(self, default: Any = None) -> Any:
        """在专用线程执行器中异步读取，避免阻塞主事件循环。"""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_get_sqlite_executor(), self.read, default)

    async def awrite(self, data: Any) -> None:
        """在专用线程执行器中异步写入，避免阻塞主事件循环。"""
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(_get_sqlite_executor(), self.write, data)

    async def aupdate(self, change: Callable[[Any], Any], default: Any = None) -> Any:
        """在专用线程执行器中异步执行读-改-写事务。"""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_get_sqlite_executor(), self.update, change, default)

    async def adelete(self) -> None:
        """在专用线程执行器中异步删除状态行。"""
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(_get_sqlite_executor(), self.delete)


class StateDocs:
    """一组小状态。``kinds``：种类 → 旧文件名；每种挂成同名属性。用法同 ``KeyedDocs``。"""

    def __init__(self, data_dir: str, kinds: dict[str, str]):
        self._data_dir = data_dir
        self._kinds = dict(kinds)
        self._db_path = ""
        self._conn: sqlite3.Connection | None = None
        self._docs = {kind: WholeDoc(name, JsonFile(os.path.join(data_dir, name))) for kind, name in kinds.items()}
        for kind, doc in self._docs.items():
            setattr(self, kind, doc)

    @property
    def in_database(self) -> bool:
        return self._conn is not None

    def _importers(self) -> Iterable[_WholeImporter]:
        return (_WholeImporter(name) for name in self._kinds.values())

    def connect(self, db_path: str) -> None:
        report = MigrationRunner(db_path, self._data_dir).run(self._importers())
        for name in report.disabled_modules:
            logger.warning(f"[BiliBot] {name} 旧状态这次没导入（{report.results[name].reason}），新状态照常写进数据库")
        conn = sqlite3.connect(db_path, timeout=5.0, check_same_thread=False)
        _configure_connection(conn)
        _create_table(conn)
        conn.commit()
        self._conn, self._db_path = conn, db_path
        for doc in self._docs.values():
            doc._conn = conn
            doc._invalidate_cache()
            doc._warm_cache()

    def export_json(self) -> list[str]:
        if self._conn is None:
            return []
        runner = MigrationRunner(self._db_path, self._data_dir)
        return [path for importer in self._importers() for path in runner.export(importer)]

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
            for doc in self._docs.values():
                doc._conn = None
                doc._invalidate_cache()
