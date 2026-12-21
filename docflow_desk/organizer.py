"""
organizer.py — planejar, aplicar e desfazer a organização das pastas do usuário.

    plan()   olha o primeiro nível das pastas vigiadas e decide o que faria (não mexe em nada)
    apply()  executa o plano registrando CADA movimento no diário
    undo()   devolve os arquivos de um lote ao lugar de origem

Garantias (cobertas por testes, inclusive um teste de "conservação": o conteúdo de todos os
arquivos antes e depois é exatamente o mesmo):
  1. Nada é apagado.   2. Nada é sobrescrito (nome repetido ganha _2, _3...).
  3. Nunca entra em subpastas.   4. Pastas de projeto só podem ser RENOMEADAS (opcional).
  5. Arquivos recentes, parciais, ocultos, links, em uso e "só na nuvem" são deixados em paz.
  6. Tudo vai para o diário; `undo` desfaz um lote inteiro.
"""

from __future__ import annotations

import logging
import os
import re
import string
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path
from typing import Callable

from .config import Config, Rule, is_project_dir, is_within, normalize_name, suggest_project_name, validate_root
from .fileops import no_clobber_move, rename_checked, sha256_file, unique_path
from .journal import Journal
from .platform_support import InUseProbe, Platform

log = logging.getLogger("docflow_desk.organizer")

REASONS = {
    "oculto": "oculto",
    "ignorado": "protegido/ignorado (chaves, atalhos, arquivos temporários de programas...)",
    "parcial": "download ainda em andamento",
    "recente": "modificado há pouco tempo",
    "em_uso": "aberto por algum programa",
    "link_simbolico": "link simbólico / junção",
    "nuvem": "arquivo só na nuvem (OneDrive); mexer baixaria o arquivo",
    "sem_regra": "tipo sem regra (deixado onde está)",
    "ja_organizado": "já está no lugar certo",
    "sem_permissao": "sem permissão de escrita",
    "pasta_ignorada": "pasta (conteúdo intocável)",
    "pasta_do_sistema": "pasta padrão do sistema",
    "projeto_nome_ok": "projeto com nome já adequado",
    "projeto_com_venv": "projeto com ambiente virtual (renomear quebraria o venv)",
    "projeto_com_compose": "projeto com docker compose (renomear mudaria os volumes)",
    "projeto_em_uso": "projeto em uso (terminal ou editor aberto nele)",
    "projeto_sem_verificacao": "não dá para saber se o projeto está em uso neste sistema (instale psutil)",
    "nome_ja_existe": "já existe uma pasta com o nome sugerido",
}
_LOCK = threading.Lock()


# ── estruturas ───────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class PlannedMove:
    src: Path
    dest_dir: Path
    rule: str
    size: int = 0
    kind: str = "file"            # "file" ou "dir" (renomear pasta de projeto)
    new_name: str | None = None   # só para kind == "dir"
    docflow: bool = False


@dataclass
class Plan:
    moves: list[PlannedMove] = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    examples: dict[str, list[str]] = field(default_factory=dict)

    def skip(self, reason: str, path: Path | str) -> None:
        self.skipped[reason] += 1
        names = self.examples.setdefault(reason, [])
        if len(names) < 3:
            names.append(os.path.basename(str(path)))

    @property
    def files(self) -> list[PlannedMove]:
        return [m for m in self.moves if m.kind == "file"]

    @property
    def renames(self) -> list[PlannedMove]:
        return [m for m in self.moves if m.kind == "dir"]


@dataclass
class BatchResult:
    batch_id: str | None = None
    moved: int = 0
    duplicates: int = 0
    renamed: int = 0
    errors: int = 0


@dataclass
class UndoResult:
    batch_id: str | None = None
    restored: int = 0
    missing: int = 0
    blocked: int = 0
    renamed_on_restore: int = 0


# ── organizador ──────────────────────────────────────────────────────────────
class Organizer:
    def __init__(self, cfg: Config, journal: Journal, plat: Platform | None = None,
                 probe: InUseProbe | None = None, now: Callable[[], float] = time.time):
        self.cfg = cfg
        self.journal = journal
        self.plat = plat or Platform()
        self.probe = probe if probe is not None else self.plat.probe(cfg.check_open_files)
        self._now = now
        self._standard = {os.path.normcase(os.path.realpath(p)) for p in self.plat.standard_dirs(cfg.home)}
        fixed = journal.reconcile_pending()
        if fixed:
            log.warning("Diário: %d movimento(s) interrompido(s) foram reconciliados.", fixed)

    # ---------- planejamento (somente leitura) ----------
    def plan(self) -> Plan:
        plan = Plan()
        self.probe.refresh()
        for root in self.cfg.watch:
            reason = validate_root(root, self.cfg.home, self.plat)
            if reason:
                log.error("Pasta vigiada recusada (%s): %s", reason, root)
                continue
            if not root.is_dir():
                log.warning("Pasta vigiada não existe: %s", root)
                continue
            try:
                entries = sorted(os.scandir(root), key=lambda e: e.name.lower())
            except OSError as exc:
                log.error("Não foi possível listar %s: %s", root, exc)
                continue
            for entry in entries:
                try:
                    self._consider(entry, plan)
                except OSError as exc:
                    log.warning("Ignorando %s: %s", entry.path, exc)
                    plan.skip("sem_permissao", entry.path)
        return plan

    def _is_link(self, entry: os.DirEntry) -> bool:
        if entry.is_symlink():
            return True
        is_junction = getattr(entry, "is_junction", None)  # Python 3.12+ no Windows
        return bool(is_junction and is_junction())

    def _consider(self, entry: os.DirEntry, plan: Plan) -> None:
        path, name = Path(entry.path), entry.name
        st = entry.stat(follow_symlinks=False)
        attrs = getattr(st, "st_file_attributes", None)
        if self.plat.is_cloud_placeholder(attrs):
            return plan.skip("nuvem", path)
        if self._is_link(entry):
            return plan.skip("link_simbolico", path)
        if self.plat.is_hidden(name, attrs):
            return plan.skip("oculto", path)
        if entry.is_dir(follow_symlinks=False):
            return self._consider_dir(path, st, plan)
        if not entry.is_file(follow_symlinks=False):
            return plan.skip("sem_regra", path)
        low = name.lower()
        if any(fnmatch(low, pat) for pat in self.cfg.ignore):
            return plan.skip("ignorado", path)
        if low.endswith(self.cfg.partial_suffixes) or low.endswith("~"):
            return plan.skip("parcial", path)
        if self._now() - st.st_mtime < self.cfg.min_age_minutes * 60:
            return plan.skip("recente", path)
        rule, template = self._match(name)
        if rule is None:
            return plan.skip("sem_regra", path)
        docflow = template == "@docflow"
        if docflow:
            target = self.cfg.docflow_input
            if target is None or not target.is_dir():
                docflow = False
                template = _DOCFLOW_FALLBACK
            else:
                dest_dir = target
        if not docflow:
            dest_dir = self._resolve_dest(template, path, st.st_mtime)
        if os.path.normcase(os.path.abspath(dest_dir)) == os.path.normcase(os.path.abspath(path.parent)):
            return plan.skip("ja_organizado", path)
        if not os.access(path.parent, os.W_OK):
            return plan.skip("sem_permissao", path)
        if self.probe.file_in_use(path):
            return plan.skip("em_uso", path)
        plan.moves.append(PlannedMove(src=path, dest_dir=dest_dir, rule=rule.name, size=st.st_size, docflow=docflow))

    def _consider_dir(self, path: Path, st: os.stat_result, plan: Plan) -> None:
        """Pasta: NUNCA entra. No máximo, se for um projeto com nome ruim (e o recurso estiver ligado), propõe renomear."""
        real = os.path.normcase(os.path.realpath(path))
        if real in self._standard:
            return plan.skip("pasta_do_sistema", path)
        if (not self.cfg.rename_projects or real == os.path.normcase(os.path.realpath(self.cfg.base_dir))
                or os.path.ismount(path) or not is_project_dir(path)):
            return plan.skip("pasta_ignorada", path)
        new_name = suggest_project_name(path.name)
        if new_name is None:
            return plan.skip("projeto_nome_ok", path)
        if os.path.lexists(path.parent / new_name):
            return plan.skip("nome_ja_existe", path)
        if any(os.path.lexists(path / m) for m in (".venv", "venv", "env/pyvenv.cfg")):
            return plan.skip("projeto_com_venv", path)
        if any(os.path.lexists(path / m) for m in ("docker-compose.yml", "docker-compose.yaml",
                                                   "compose.yaml", "compose.yml")):
            return plan.skip("projeto_com_compose", path)
        if self._now() - st.st_mtime < self.cfg.min_age_minutes * 60:
            return plan.skip("recente", path)
        if self.cfg.check_open_files:
            if not self.probe.can_check_dirs:
                return plan.skip("projeto_sem_verificacao", path)
            if self.probe.dir_in_use(path):
                return plan.skip("projeto_em_uso", path)
        plan.moves.append(PlannedMove(src=path, dest_dir=path.parent, rule="Renomear projeto",
                                      kind="dir", new_name=new_name))

    def _match(self, name: str) -> tuple[Rule | None, str]:
        low, norm = name.lower(), normalize_name(name)
        for rule in self.cfg.rules:
            if rule.extensions and not any(low.endswith("." + e) for e in rule.extensions):
                continue
            if rule.name_regex and not rule.name_regex.search(norm):
                continue
            return rule, rule.dest
        if self.cfg.unknown_dest:
            return Rule("Outros", self.cfg.unknown_dest), self.cfg.unknown_dest
        return None, ""

    def _resolve_dest(self, template: str, path: Path, mtime: float) -> Path:
        when = datetime.fromtimestamp(mtime)
        ext = re.sub(r"[^a-z0-9]", "", path.suffix.lower()) or "sem_extensao"
        text = string.Formatter().vformat(template, (), {"year": f"{when.year}", "month": f"{when.month:02d}",
                                                         "ext": ext})
        if text.startswith("~"):
            text = str(self.cfg.home) + text[1:]
        dest = Path(os.path.expandvars(text))
        return dest if dest.is_absolute() else self.cfg.base_dir / dest

    # ---------- execução ----------
    def apply(self, plan: Plan) -> BatchResult:
        result = BatchResult()
        if not plan.moves:
            return result
        if not self.plat.can_apply:
            raise RuntimeError(f"{self.plat.label}: este sistema só permite simulação; nada foi movido.")
        result.batch_id = self.journal.start_batch("apply", str(self.cfg.base_dir))
        for mv in plan.moves:
            try:
                if mv.kind == "dir":
                    self._rename_dir(mv, result)
                else:
                    self._move_file(mv, result)
            except Exception as exc:  # um arquivo com problema não pode parar o lote
                result.errors += 1
                log.error("Falha ao organizar %s: %s", mv.src.name, exc)
        log.info("Lote %s: %d movido(s), %d duplicata(s), %d pasta(s) renomeada(s), %d erro(s).",
                 result.batch_id, result.moved, result.duplicates, result.renamed, result.errors)
        return result

    def _move_file(self, mv: PlannedMove, result: BatchResult) -> None:
        dest_dir, rule = mv.dest_dir, mv.rule
        with _LOCK:
            if not mv.src.exists():
                return
            candidate = dest_dir / mv.src.name
            if not mv.docflow and candidate.is_file() and candidate.stat().st_size == mv.src.stat().st_size:
                if sha256_file(candidate) == sha256_file(mv.src):  # cópia idêntica: separa, não apaga
                    dest_dir, rule = self.cfg.duplicates_dir, "Duplicata exata"
            for _ in range(50):  # a corrida com outro processo só pode custar uma nova tentativa
                dest = unique_path(dest_dir, mv.src.name)
                row = self.journal.begin(result.batch_id, mv.src, dest, rule, mv.size, "file")
                try:
                    no_clobber_move(mv.src, dest)
                except FileExistsError:
                    self.journal.finish(row, "failed", "destino ocupado; nova tentativa")
                    continue
                except Exception as exc:
                    self.journal.finish(row, "failed", str(exc)[:200])
                    raise
                self.journal.finish(row, "done")
                break
            else:
                raise OSError("não foi possível achar um nome livre")
        if rule == "Duplicata exata":
            result.duplicates += 1
        else:
            result.moved += 1
        log.info("Movido [%s]: %s -> %s", rule, mv.src.name, dest)

    def _rename_dir(self, mv: PlannedMove, result: BatchResult) -> None:
        dest = mv.src.parent / (mv.new_name or mv.src.name)
        with _LOCK:
            row = self.journal.begin(result.batch_id, mv.src, dest, mv.rule, 0, "dir")
            try:
                rename_checked(mv.src, dest)  # só renomeia a pasta; o conteúdo não é tocado
            except Exception as exc:
                self.journal.finish(row, "failed", str(exc)[:200])
                raise
            self.journal.finish(row, "done")
        result.renamed += 1
        log.info("Projeto renomeado: %s -> %s", mv.src.name, dest.name)

    def run_once(self, execute: bool) -> tuple[Plan, BatchResult | None]:
        plan = self.plan()
        return plan, (self.apply(plan) if execute else None)

    # ---------- desfazer ----------
    def undo(self, batch_id: str | None = None) -> UndoResult:
        batch = batch_id or self.journal.last_batch_with_moves()
        result = UndoResult(batch_id=batch)
        if not batch:
            return result
        base = Path(self.journal.batch_base(batch) or self.cfg.base_dir)
        for row in self.journal.moves(batch, "done"):  # do último para o primeiro
            src, dest = Path(row["src"]), Path(row["dest"])
            try:
                if not os.path.lexists(dest):
                    self.journal.finish(row["id"], "undo_failed", "o arquivo não está mais no destino")
                    result.missing += 1
                elif row["kind"] == "dir":
                    if os.path.lexists(src):
                        self.journal.finish(row["id"], "undo_failed", "o nome original está ocupado")
                        result.blocked += 1
                    else:
                        rename_checked(dest, src)
                        self.journal.finish(row["id"], "undone")
                        result.restored += 1
                else:
                    target = unique_path(src.parent, src.name) if os.path.lexists(src) else src
                    src.parent.mkdir(parents=True, exist_ok=True)
                    no_clobber_move(dest, target)
                    note = "" if target == src else f"restaurado como {target.name}"
                    self.journal.finish(row["id"], "undone", note)
                    result.restored += 1
                    result.renamed_on_restore += bool(note)
                    self._prune_empty(dest.parent, base)
            except Exception as exc:
                self.journal.finish(row["id"], "undo_failed", str(exc)[:200])
                result.blocked += 1
                log.error("Não consegui desfazer %s: %s", dest.name, exc)
        return result

    def _prune_empty(self, directory: Path, base: Path) -> None:
        """Remove pastas vazias que o próprio organizador criou (rmdir nunca apaga conteúdo)."""
        while not os.path.samefile(directory, base) and is_within(directory, base):
            try:
                directory.rmdir()
            except OSError:
                return
            directory = directory.parent


_DOCFLOW_FALLBACK = "Documentos/PDFs/{year}"


# ── execução em segundo plano ────────────────────────────────────────────────
class BackgroundService:
    """Repete plan/apply a cada `interval_minutes`. Em modo `simulate` só registra no log."""

    def __init__(self, organizer: Organizer, stop_event: threading.Event):
        self._org = organizer
        self._stop = stop_event
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        cfg = self._org.cfg
        log.info("Organizador ativo (%s) a cada %d min em %s. Pastas: %s", "SIMULAÇÃO" if cfg.dry_run else "REAL",
                 cfg.interval_minutes, self._org.plat.label, ", ".join(str(w) for w in cfg.watch))
        self._thread = threading.Thread(target=self._loop, name="docflow-desk", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                plan, result = self._org.run_once(execute=not self._org.cfg.dry_run)
                if result is None and plan.moves:
                    log.info("SIMULAÇÃO: %d item(ns) seriam organizados. Use `docflow-desk plan` para ver o plano; "
                             "para organizar sozinho, defina mode: auto no desk.yaml.", len(plan.moves))
            except Exception:
                log.exception("Erro no organizador (o serviço continua)")
            self._stop.wait(self._org.cfg.interval_minutes * 60)

    def join(self, timeout: float = 5) -> None:
        if self._thread:
            self._thread.join(timeout)
