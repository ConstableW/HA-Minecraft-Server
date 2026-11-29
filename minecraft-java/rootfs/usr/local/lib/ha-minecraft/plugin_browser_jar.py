"""JAR name validation, descriptor inspection and multipart decoding for the browser.

No configuration or mutable browser state is held here.
"""
import re
import zipfile
from pathlib import Path


def safe_plugin_name(name):
    name = Path(name).name.strip()
    if not name or not name.lower().endswith(".jar"):
        return ""
    if not re.fullmatch(r"[A-Za-z0-9._+ -]+\.jar", name):
        return ""
    return name


def jar_plugin_descriptor(path):
    try:
        with zipfile.ZipFile(path) as jar:
            names = set(jar.namelist())
            descriptor_name = next((item for item in ("plugin.yml", "paper-plugin.yml") if item in names), "")
            if not descriptor_name:
                return {"name": "", "descriptor": "", "valid": None, "warning": "kein plugin.yml"}
            text = jar.read(descriptor_name).decode("utf-8", errors="replace")
            match = re.search(r"(?im)^name:\s*['\"]?([^'\"\r\n#]+)", text)
            plugin_name = match.group(1).strip() if match else ""
            warning = ""
            valid = True
            if not plugin_name:
                valid = False
                warning = "plugin.yml ohne name"
            elif not re.fullmatch(r"[A-Za-z0-9_.-]+", plugin_name):
                valid = False
                warning = "ungueltiger interner Name"
            return {"name": plugin_name, "descriptor": descriptor_name, "valid": valid, "warning": warning}
    except (OSError, zipfile.BadZipFile):
        return {"name": "", "descriptor": "", "valid": False, "warning": "keine gueltige JAR"}


def parse_multipart(body, boundary):
    marker = b"--" + boundary
    for part in body.split(marker):
        part = part.strip(b"\r\n")
        if not part or part == b"--" or b"\r\n\r\n" not in part:
            continue
        raw_headers, content = part.split(b"\r\n\r\n", 1)
        if content.endswith(b"\r\n"):
            content = content[:-2]
        headers = raw_headers.decode("utf-8", errors="replace")
        disposition = next((line for line in headers.splitlines() if line.lower().startswith("content-disposition:")), "")
        filename_match = re.search(r'filename="([^"]*)"', disposition)
        if filename_match:
            yield filename_match.group(1), content
