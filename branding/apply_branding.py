"""Aplica a marca própria sobre o código do RustDesk na hora da compilação.

Uso: python branding/apply_branding.py --root . --variant tecnico|suporte

Toda regra precisa casar com o código atual; se o upstream mudar um texto,
o script falha (BrandingError) em vez de gerar um executável com a marca antiga.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

CONFIG_RS = "libs/hbb_common/src/config.rs"
VARIANTS = ("tecnico", "suporte")
REQUIRED = ("product_name", "app_name", "rendezvous_server", "rs_pub_key")
PLACEHOLDER = "PREENCHER"
SETTINGS_MAPS = {
    "HARD_SETTINGS": "hard_settings",
    "BUILTIN_SETTINGS": "builtin_settings",
    "OVERWRITE_SETTINGS": "overwrite_settings",
    "DEFAULT_DISPLAY_SETTINGS": "default_display_settings",
}


class BrandingError(Exception):
    pass


def load_branding(path: Path, variant: str) -> dict:
    if variant not in VARIANTS:
        raise BrandingError(f"variante desconhecida: {variant!r} (use {', '.join(VARIANTS)})")
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    b = {**{k: {} for k in SETTINGS_MAPS.values()}, "rules": [], "files": [], "check_paths": [], "allow": []}
    b.update(data.get("common", {}))
    variant_data = data.get("variants", {}).get(variant)
    if variant_data is None:
        raise BrandingError(f"variante {variant!r} ausente em {path}")
    for key, value in variant_data.items():
        if key in ("rules", "files", "check_paths", "allow"):
            b[key] = list(b.get(key, [])) + list(value)
        elif key in SETTINGS_MAPS.values():
            b[key] = {**b.get(key, {}), **value}
        else:
            b[key] = value
    for key in REQUIRED:
        value = b.get(key)
        if not value or PLACEHOLDER in str(value):
            raise BrandingError(f"campo obrigatório não preenchido: {key}")
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_-]*", b["app_name"]):
        raise BrandingError(
            f"app_name inválido para instalar no Windows: {b['app_name']!r} "
            "(use só letras sem acento, números, hífen e sublinhado)"
        )
    return b


def replace_once(text: str, old: str, new: str, where: str) -> str:
    if old not in text:
        raise BrandingError(f"{where}: texto não encontrado: {old!r}")
    return text.replace(old, new)


def _sub_required(pattern: str, repl: str, text: str, name: str) -> str:
    out, n = re.subn(pattern, lambda _m: repl, text, count=1, flags=re.MULTILINE)
    if n != 1:
        raise BrandingError(f"{CONFIG_RS}: declaração de {name} não encontrada")
    return out


def _rust_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _map_init(settings: dict) -> str:
    if not settings:
        return "Default::default()"
    pairs = ", ".join(f"({_rust_str(k)}.to_owned(), {_rust_str(v)}.to_owned())" for k, v in settings.items())
    return f"RwLock::new(HashMap::from([{pairs}]))"


def patch_config_rs(text: str, b: dict) -> str:
    text = _sub_required(
        r"^pub const RENDEZVOUS_SERVERS: &\[&str\] = &\[.*?\];$",
        f"pub const RENDEZVOUS_SERVERS: &[&str] = &[{_rust_str(b['rendezvous_server'])}];",
        text,
        "RENDEZVOUS_SERVERS",
    )
    text = _sub_required(
        r'^pub const RS_PUB_KEY: &str = ".*?";$',
        f"pub const RS_PUB_KEY: &str = {_rust_str(b['rs_pub_key'])};",
        text,
        "RS_PUB_KEY",
    )
    text = _sub_required(
        r'^(\s*)pub static ref APP_NAME: RwLock<String> = RwLock::new\(".*?"\.to_owned\(\)\);$',
        f"    pub static ref APP_NAME: RwLock<String> = RwLock::new({_rust_str(b['app_name'])}.to_owned());",
        text,
        "APP_NAME",
    )
    for name, key in SETTINGS_MAPS.items():
        text = _sub_required(
            rf"^\s*pub static ref {name}: RwLock<HashMap<String, String>> = Default::default\(\);$",
            f"    pub static ref {name}: RwLock<HashMap<String, String>> = {_map_init({k: _fill_markers(v, b, name) for k, v in (b.get(key) or {}).items()})};",
            text,
            name,
        )
    return text


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="")


def _fill_markers(value: str, b: dict, where: str) -> str:
    def sub(m: re.Match) -> str:
        key = m.group(1)
        if key not in b or isinstance(b[key], (dict, list)):
            raise BrandingError(f"{where}: marcador desconhecido @@{key}@@")
        return str(b[key])

    return re.sub(r"@@(\w+)@@", sub, value)


def apply(root: Path, b: dict) -> list[str]:
    root = Path(root)
    changed: list[str] = []

    cfg = root / CONFIG_RS
    _write(cfg, patch_config_rs(_read(cfg), b))
    changed.append(CONFIG_RS)

    for rule in b.get("rules", []):
        target = root / rule["path"]
        if not target.exists():
            raise BrandingError(f"{rule['path']}: arquivo não existe")
        new = _fill_markers(rule["replace"], b, rule["path"])
        _write(target, replace_once(_read(target), rule["find"], new, rule["path"]))
        if rule["path"] not in changed:
            changed.append(rule["path"])

    for item in b.get("files", []):
        src, dst = root / item["from"], root / item["to"]
        if not src.exists():
            raise BrandingError(f"{item['from']}: arquivo de marca não existe")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        if item["to"] not in changed:
            changed.append(item["to"])

    return changed


def find_leftover_brand(root: Path, paths: list[str], allow: list[str]) -> list[str]:
    hits: list[str] = []
    for rel in paths:
        path = Path(root) / rel
        if not path.exists():
            raise BrandingError(f"{rel}: arquivo de verificação não existe")
        for n, line in enumerate(_read(path).splitlines(), start=1):
            if "RustDesk" in line and not any(a in line for a in allow):
                hits.append(f"{rel}:{n}")
    return hits


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".")
    parser.add_argument("--variant", required=True, choices=VARIANTS)
    parser.add_argument("--config", default=None, help="padrão: <root>/branding/branding.json")
    args = parser.parse_args(argv)
    root = Path(args.root)
    try:
        b = load_branding(Path(args.config) if args.config else root / "branding" / "branding.json", args.variant)
        changed = apply(root, b)
        for rel in changed:
            print(f"alterado: {rel}")
        leftovers = find_leftover_brand(root, b.get("check_paths", []), b.get("allow", []))
    except BrandingError as exc:
        print(f"ERRO de marca: {exc}", file=sys.stderr)
        return 1
    for hit in leftovers:
        print(f"marca antiga restante: {hit}", file=sys.stderr)
    print(f"{len(leftovers)} ocorrências restantes")
    return 1 if leftovers else 0


if __name__ == "__main__":
    sys.exit(main())
