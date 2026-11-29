"""Small deterministic plugin archives for offline identity/hash tests."""
import io
import zipfile


def jar_bytes(name="Geyser-Spigot", version="2.11.0"):
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as jar:
        jar.writestr(zipfile.ZipInfo("plugin.yml"), f"name: {name}\nversion: {version}\n")
    return content.getvalue()
