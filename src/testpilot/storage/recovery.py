from contextlib import closing
from datetime import datetime
from pathlib import Path, PurePosixPath
from shutil import copyfile, copyfileobj
from tempfile import TemporaryDirectory
from uuid import uuid4
import io
import json
import sqlite3
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile


MAX_ARCHIVE = 64 * 1024 * 1024
MAX_EXPANDED = 256 * 1024 * 1024
ATTACHMENTS = {"reports", "visual-baselines", "attachments"}


def write_backup(db, archive):
    with TemporaryDirectory(prefix="testpilot-backup-") as scratch:
        snapshot = Path(scratch) / "testpilot.db"
        with db.connect() as source, closing(sqlite3.connect(snapshot)) as target:
            source.backup(target)
            if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("数据库快照校验失败。")
        root = db.path.parent.resolve()
        files = sorted(file for directory in ATTACHMENTS for file in (root / directory).rglob("*")
                       if file.is_file() and file.resolve().is_relative_to(root))
        if len(files) > 1998 or sum(file.stat().st_size for file in files) + snapshot.stat().st_size > MAX_EXPANDED:
            raise ValueError("数据库与附件超过备份大小或文件数量上限。")
        with ZipFile(archive, "w", compression=ZIP_DEFLATED) as bundle:
            bundle.write(snapshot, "testpilot.db")
            attachments = []
            for file in files:
                name = file.relative_to(root).as_posix()
                bundle.write(file, name)
                attachments.append(name)
            bundle.writestr("manifest.json", json.dumps({"format": 2, "attachment_index": attachments}, ensure_ascii=False))
        if archive.stat().st_size > MAX_ARCHIVE:
            raise ValueError("压缩备份超过 64 MB。")


def _extract(content, target):
    try:
        with ZipFile(io.BytesIO(content)) as bundle:
            entries = bundle.infolist()
            names = {item.filename for item in entries}
            if (len(entries) > 2000 or len(entries) != len(names)
                    or sum(item.file_size for item in entries) > MAX_EXPANDED
                    or not {"testpilot.db", "manifest.json"} <= names):
                raise ValueError("备份结构或大小无效。")
            for item in entries:
                name = item.filename
                parts = PurePosixPath(name).parts
                valid = (name in {"testpilot.db", "manifest.json"} or len(parts) >= 2 and parts[0] in ATTACHMENTS)
                if (not valid or any(part in ("..", ".") for part in parts) or chr(92) in name or ":" in name
                        or any(part.rstrip(" .") != part for part in parts) or item.is_dir()
                        or (item.external_attr >> 16) & 0o170000 == 0o120000):
                    raise ValueError("备份包含无效的文件路径。")
                destination = target.joinpath(*parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(item) as source, destination.open("xb") as output:
                    copyfileobj(source, output)
            manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
            if not isinstance(manifest, dict) or manifest.get("format") not in (1, 2):
                raise ValueError("不支持该备份格式。")
    except (BadZipFile, json.JSONDecodeError, OSError, RuntimeError) as error:
        raise ValueError("无法读取备份压缩包。") from error
    return len(names) - 2


def _validate(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("备份数据库完整性校验失败。")
        tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"projects", "test_cases", "test_runs", "reports", "schema_version"} <= tables:
            raise ValueError("备份缺少 TestPilot 数据表。")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' LIMIT 1").fetchone():
            raise ValueError("备份含有不受支持的数据库触发器。")
        return {key: db.execute(sql).fetchone()[0] for key, sql in {
            "projects": "SELECT count(*) FROM projects", "cases": "SELECT count(*) FROM test_cases",
            "runs": "SELECT count(*) FROM test_runs",
        }.items()}


def recover_backup(active_db, content, restore=False):
    recovery = active_db.path.parent / "recovered-workspaces"
    if restore:
        recovery.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="testpilot-recovery-", dir=recovery if restore else None) as folder:
        extracted = Path(folder) / "snapshot"
        extracted.mkdir()
        attachments = _extract(content, extracted)
        path = extracted / "testpilot.db"
        try:
            summary = _validate(path) | {"attachments": attachments}
        except sqlite3.Error as error:
            raise ValueError("备份数据库无法读取或表结构无效。") from error
        if not restore:
            return summary
        destination = recovery / (datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8])
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            for identifier, html, json_file in db.execute("SELECT id,html_path,json_path FROM reports").fetchall():
                paths = []
                for old in (html, json_file):
                    name = str(old or "").replace(chr(92), "/").rsplit("/", 1)[-1]
                    paths.append(str(destination / "reports" / name) if name and (extracted / "reports" / name).is_file() else "")
                db.execute("UPDATE reports SET html_path=?,json_path=? WHERE id=?", (*paths, identifier))
            db.commit()
        key = active_db.path.parent / "config" / "master.key"
        if key.is_file():
            (extracted / "config").mkdir()
            copyfile(key, extracted / "config" / "master.key")
        extracted.rename(destination)
        return summary | {"database": str((destination / "testpilot.db").resolve())}
