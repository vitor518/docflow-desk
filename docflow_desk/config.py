"""
config.py — configuração do DocFlow Desk.

Camadas, da mais fraca para a mais forte:
  1. padrões embutidos;
  2. política da empresa (arquivo de TI, vale para o computador todo);
  3. arquivo do usuário;
  4. seção `enforce:` da política da empresa (o usuário NÃO consegue sobrescrever).

Garantias de segurança que NÃO dependem de configuração:
  * nunca entra em subpastas: só olha arquivos soltos no primeiro nível das pastas vigiadas;
  * pastas de projeto (.git, package.json...) só podem ser RENOMEADAS (e só se o recurso for ligado);
  * pastas do sistema, a pasta pessoal e pastas ocultas são recusadas;
  * nada é apagado; nada é sobrescrito.
"""

from __future__ import annotations

import os
import re
import string
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import yaml

from .platform_support import Platform

WATCH_TOKENS = {"@downloads": "DOWNLOAD", "@desktop": "DESKTOP", "@documents": "DOCUMENTS"}

# Nunca movidos, aconteça o que acontecer (chaves, segredos, atalhos, travas de programas).
HARD_IGNORE = ("*.pem", "*.key", "*.pub", "*.kdbx", "*.gpg", "*.asc", "*.p12", "*.pfx", "*.ovpn",
               "id_rsa*", "id_ed25519*", "*.desktop", "*.crt", "*.cer", "*.env", ".env*",
               "desktop.ini", "thumbs.db", "*.lnk", "*.url", "~$*")
PARTIAL_SUFFIXES = (".part", ".crdownload", ".tmp", ".temp", ".download", ".opdownload", ".partial",
                    ".aria2", ".swp", ".lock")
PROJECT_MARKERS = (".git", "package.json", "pom.xml", "pyproject.toml", "requirements.txt", "setup.py",
                   "Cargo.toml", "go.mod", "build.gradle", "composer.json", "manage.py", "Gemfile",
                   "docker-compose.yml", "docker-compose.yaml", "compose.yaml", "compose.yml",
                   ".idea", ".vscode", "Makefile", "CMakeLists.txt", "pubspec.yaml", ".project", ".sln")

_IMG = ["jpg", "jpeg", "png", "gif", "webp", "svg", "bmp", "heic", "avif", "ico", "tif", "tiff"]
_VID = ["mp4", "mkv", "avi", "mov", "webm", "flv", "wmv", "m4v"]
_AUD = ["mp3", "wav", "flac", "ogg", "m4a", "aac", "opus"]
_CODE = ["py", "js", "ts", "tsx", "jsx", "java", "c", "cpp", "h", "hpp", "go", "rs", "sh", "ps1", "bat",
         "sql", "yaml", "yml", "toml", "xml", "html", "css", "php", "rb", "kt", "cs"]

# (nome, extensões, regex do nome [normalizado: minúsculo, sem acento], destino). A primeira que casar vence.
# Regras por NOME vêm antes das por extensão ("captura de tela.png" vai para Capturas, não para Imagens).
_DEFAULT_RULES: list[dict] = [
    {"name": "Capturas de tela", "extensions": ["png", "jpg", "jpeg"],
     "match_name": r"^(captura de tela|screenshot|screen shot)", "dest": "Imagens/Capturas/{year}-{month}"},
    {"name": "Imagens de disco", "extensions": ["iso", "img"], "dest": "Instaladores/Imagens_de_Disco"},
    {"name": "Instaladores", "extensions": ["exe", "msi", "msix", "deb", "rpm", "appimage", "run", "snap",
                                            "flatpak", "flatpakref", "dmg", "apk"], "dest": "Instaladores"},
    {"name": "Dados", "extensions": ["csv", "tsv", "json", "jsonl", "parquet", "sqlite", "sqlite3", "db"],
     "dest": "Dados"},
    {"name": "Imagens", "extensions": _IMG, "dest": "Imagens/{year}/{month}"},
    {"name": "Vídeos", "extensions": _VID, "dest": "Videos/{year}"},
    {"name": "Áudio", "extensions": _AUD, "dest": "Audio"},
    {"name": "PDFs", "extensions": ["pdf"], "dest": "Documentos/PDFs/{year}"},
    {"name": "Documentos", "extensions": ["doc", "docx", "odt", "rtf", "txt", "md", "epub", "tex"],
     "dest": "Documentos/{year}"},
    {"name": "Planilhas", "extensions": ["xls", "xlsx", "xlsm", "ods"], "dest": "Planilhas"},
    {"name": "Apresentações", "extensions": ["ppt", "pptx", "odp", "key"], "dest": "Apresentacoes"},
    {"name": "Código solto", "extensions": _CODE, "dest": "Codigo_Solto"},
    {"name": "Compactados", "extensions": ["zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz", "zst"],
     "dest": "Compactados"},
    {"name": "Fontes", "extensions": ["ttf", "otf", "woff", "woff2"], "dest": "Fontes"},
]

DEFAULTS: dict = {
    "mode": "simulate",           # simulate = só mostra o plano | auto = organiza sozinho
    "interval_minutes": 10,
    "min_age_minutes": 10,
    "base_dir": "~/Organizado",
    "watch": ["@downloads", "@desktop", "@documents"],
    "check_open_files": True,
    "unknown": "leave",
    "rename_projects": False,
    "docflow_input": "",
}


class ConfigError(Exception):
    """Configuração inválida; a mensagem lista todos os problemas de uma vez."""


@dataclass(frozen=True)
class Rule:
    name: str
    dest: str
    extensions: tuple[str, ...] = ()
    name_regex: "re.Pattern[str] | None" = None


@dataclass(frozen=True)
class Config:
    mode: str
    interval_minutes: int
    min_age_minutes: float
    base_dir: Path
    watch: tuple[Path, ...]
    check_open_files: bool
    unknown_dest: str | None
    ignore: tuple[str, ...]
    partial_suffixes: tuple[str, ...]
    docflow_input: Path | None
    rules: tuple[Rule, ...]
    rename_projects: bool
    home: Path
    sources: tuple[str, ...] = ()

    @property
    def dry_run(self) -> bool:
        return self.mode != "auto"

    @property
    def duplicates_dir(self) -> Path:
        return self.base_dir / "_Duplicatas"


# ── utilitários ──────────────────────────────────────────────────────────────
def normalize_name(name: str) -> str:
    """Minúsculo e sem acentos (para casar nomes de arquivo com as regras)."""
    decomposed = unicodedata.normalize("NFKD", name)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


def _key(p: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


def is_within(child: Path | str, parent: Path | str) -> bool:
    """True se child é o próprio parent ou está dentro dele (sem diferenciar maiúsculas no Windows)."""
    c, p = _key(child), _key(parent)
    return c == p or c.startswith(p.rstrip(os.sep) + os.sep)


def validate_root(path: Path, home: Path, plat: Platform) -> str | None:
    """Devolve o motivo da recusa, ou None se a pasta pode ser usada."""
    p, home = Path(os.path.abspath(path)), Path(os.path.abspath(home))
    if len(p.parts) <= (1 if plat.is_windows else 2):
        return "é uma pasta raiz do sistema ou uma unidade inteira"
    if _key(p) == _key(home) or is_within(home, p):
        return "é a sua pasta pessoal (ou uma pasta acima dela); escolha uma subpasta, como Downloads"
    for s in plat.system_dirs(home):
        if is_within(p, s):
            return f"fica dentro de {s} (pasta do sistema)"
    rel = os.path.relpath(p, home).split(os.sep) if is_within(p, home) else list(p.parts[1:])
    if any(part.startswith(".") for part in rel):
        return "fica dentro de uma pasta oculta (.config, .ssh, .git...)"
    return None


def suggest_project_name(name: str) -> str | None:
    """
    Nome mais sensato para uma pasta de projeto, ou None se o nome já está bom.
    "meu projeto novo" -> "meu-projeto-novo";  "meu-app-main" -> "meu-app";  "App (1)" -> "app".
    """
    original = name
    low = normalize_name(name)
    messy = bool(re.search(r"[\s()\[\]]|[^\x00-\x7f]", name)) or bool(
        re.search(r"(-main|-master|\(\d+\)|[-_ ](copia|copy|backup|novo|final)\b)$", low))
    if not messy:
        return None
    s = re.sub(r"\(\d+\)$", "", low).strip()
    s = re.sub(r"[-_ ]+(main|master|copia|copy)$", "", s)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s if s and s != original else None


def is_project_dir(path: Path) -> bool:
    """Só olha o PRIMEIRO nível (existência de marcadores); nunca percorre o conteúdo."""
    return any(os.path.lexists(path / marker) for marker in PROJECT_MARKERS)


# ── regras ───────────────────────────────────────────────────────────────────
def _build_rule(raw: dict, errors: list[str], where: str) -> Rule | None:
    before = len(errors)
    name = str(raw.get("name", "")).strip()
    dest = str(raw.get("dest", "")).strip()
    exts = tuple(str(e).lower().lstrip(".") for e in raw.get("extensions", []) or [])
    regex = None
    if not name:
        errors.append(f"{where}: falta o campo 'name'.")
    if not dest:
        errors.append(f"{where} ({name or '?'}): falta o campo 'dest'.")
    if raw.get("match_name"):
        try:
            regex = re.compile(str(raw["match_name"]))
        except re.error as exc:
            errors.append(f"{where} ({name}): 'match_name' inválido: {exc}")
    if not exts and regex is None:
        errors.append(f"{where} ({name}): informe 'extensions' e/ou 'match_name'.")
    if dest == "@docflow":
        if not exts or set(exts) != {"pdf"}:
            errors.append(f"{where} ({name}): '@docflow' só pode ser usado em regras só de PDF.")
    elif dest:
        if ".." in re.split(r"[\\/]", dest):
            errors.append(f"{where} ({name}): 'dest' não pode conter '..'.")
        try:
            string.Formatter().vformat(dest, (), {"year": "2026", "month": "01", "ext": "x"})
        except (KeyError, IndexError, ValueError):
            errors.append(f"{where} ({name}): 'dest' usa um campo desconhecido. Use {{year}}, {{month}}, {{ext}}.")
    if len(errors) > before:
        return None
    return Rule(name=name, dest=dest, extensions=exts, name_regex=regex)


# ── leitura em camadas ───────────────────────────────────────────────────────
def _read_yaml(path: Path | None, errors: list[str]) -> dict:
    if not path or not Path(path).is_file():
        return {}
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except (yaml.YAMLError, OSError) as exc:
        errors.append(f"{path}: não consegui ler ({exc}).")
        return {}
    if not isinstance(data, dict):
        errors.append(f"{path}: o arquivo deve ser um mapa chave: valor.")
        return {}
    return data


def load_config(path: Path | str | None = None, plat: Platform | None = None, home: Path | None = None,
                system_path: Path | str | None = None, use_system_policy: bool = True) -> Config:
    """
    path         arquivo do usuário (padrão: o local de configuração do sistema operacional).
    system_path  política da empresa (padrão: /etc/docflow-desk/desk.yaml ou %ProgramData%\\DocFlowDesk\\desk.yaml).
    """
    plat = plat or Platform()
    home = Path(home or plat.home())
    errors: list[str] = []
    sources: list[str] = []

    sys_file = Path(system_path) if system_path else plat.system_config_file()
    usr_file = Path(path) if path else plat.user_config_file(home)
    policy = _read_yaml(sys_file, errors) if use_system_policy else {}
    if policy:
        sources.append(f"política da empresa: {sys_file}")
    user = _read_yaml(usr_file, errors)
    if user:
        sources.append(f"usuário: {usr_file}")
    enforced = policy.pop("enforce", None) or {}
    raw = {**DEFAULTS, **policy, **user, **enforced}

    def expand(value) -> Path:
        token = WATCH_TOKENS.get(str(value).strip().lower())
        if token:
            return plat.known_dir(token, home)
        text = str(value)
        if text.startswith("~"):
            text = str(home) + text[1:]
        text = os.path.expandvars(text)
        p = Path(text)
        return p if p.is_absolute() else home / p

    base_dir = expand(raw["base_dir"])
    reason = validate_root(base_dir, home, plat)
    if reason:
        errors.append(f"base_dir '{base_dir}' recusado: {reason}.")

    watch_raw = raw.get("watch") or []
    watch: list[Path] = []
    for item in watch_raw:
        w = expand(item)
        reason = validate_root(w, home, plat)
        if reason:
            errors.append(f"pasta vigiada '{w}' recusada: {reason}.")
        elif _key(w) == _key(base_dir):
            errors.append(f"pasta vigiada '{w}' não pode ser igual ao base_dir.")
        else:
            watch.append(w)
    if not watch_raw:
        errors.append("'watch' está vazio: informe ao menos uma pasta.")

    rules: list[Rule] = []
    for i, r in enumerate(raw.get("extra_rules") or [], 1):
        rule = _build_rule(r, errors, f"extra_rules[{i}]")
        if rule:
            rules.append(rule)
    source = raw["rules"] if raw.get("rules") is not None else _DEFAULT_RULES
    for i, r in enumerate(source, 1):
        rule = _build_rule(r, errors, f"rules[{i}]")
        if rule:
            rules.append(rule)

    for r in rules:  # destinos absolutos também passam pela validação de segurança
        if r.dest != "@docflow" and (r.dest.startswith("~") or Path(r.dest.split("{")[0] or r.dest).is_absolute()):
            reason = validate_root(expand(r.dest.split("{")[0].rstrip("/\\") or r.dest), home, plat)
            if reason:
                errors.append(f"regra '{r.name}': destino recusado: {reason}.")

    mode = str(raw.get("mode", "simulate")).strip().lower()
    if mode not in ("simulate", "auto"):
        errors.append("'mode' deve ser 'simulate' ou 'auto'.")
    elif mode == "auto" and not plat.can_apply:
        errors.append(f"'mode: auto' não é suportado em {plat.label}; só Windows e Linux podem mover arquivos.")

    unknown = raw.get("unknown", "leave")
    unknown_dest = None if str(unknown).lower() in ("leave", "deixar", "none", "") else str(unknown)
    ignore = tuple(HARD_IGNORE) + tuple(str(x).lower() for x in raw.get("ignore") or [])
    suffixes = tuple(dict.fromkeys(PARTIAL_SUFFIXES + tuple(str(s).lower() for s in raw.get("partial_suffixes") or [])))
    docflow_raw = str(raw.get("docflow_input") or "").strip()
    docflow_input = expand(docflow_raw) if docflow_raw else None

    try:
        interval = max(1, int(raw["interval_minutes"]))
        min_age = max(0.0, float(raw["min_age_minutes"]))
    except (TypeError, ValueError):
        errors.append("'interval_minutes' e 'min_age_minutes' devem ser números.")
        interval, min_age = 10, 10.0

    if errors:
        raise ConfigError("Configuração inválida:\n  - " + "\n  - ".join(errors))

    return Config(
        mode=mode, interval_minutes=interval, min_age_minutes=min_age, base_dir=base_dir, watch=tuple(watch),
        check_open_files=bool(raw["check_open_files"]), unknown_dest=unknown_dest, ignore=ignore,
        partial_suffixes=suffixes, docflow_input=docflow_input, rules=tuple(rules),
        rename_projects=bool(raw["rename_projects"]), home=home, sources=tuple(sources),
    )
