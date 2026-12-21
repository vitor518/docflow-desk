"""
cli.py — linha de comando.

    docflow-desk                 (= plan) SIMULA: mostra o que seria feito, sem mexer em nada
    docflow-desk apply           organiza de verdade (pede confirmação; use --yes para não perguntar)
    docflow-desk undo [LOTE]     desfaz o último lote (ou o lote indicado)
    docflow-desk history         lista os últimos lotes
    docflow-desk run             fica em segundo plano organizando a cada N minutos
    docflow-desk info            mostra o sistema detectado, pastas, política e configuração em uso
    docflow-desk install         inicia sozinho quando o usuário entrar (Windows: tarefa agendada; Linux: systemd)
    docflow-desk uninstall       remove o início automático

Também funciona como:  python -m docflow_desk ...
"""

from __future__ import annotations

import argparse
import sys
import threading
from collections import defaultdict
from dataclasses import replace
from pathlib import Path

from . import __version__, service
from .config import Config, ConfigError, load_config, validate_root
from .config import _key as path_key
from .journal import Journal
from .organizer import REASONS, BackgroundService, Organizer, Plan
from .platform_support import Platform


def _human(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def _short(path: Path, home: Path) -> str:
    try:
        return "~" + "/" + Path(path).relative_to(home).as_posix()
    except ValueError:
        return str(path)


def sync_warnings(cfg: Config) -> list[str]:
    """OneDrive/pastas sincronizadas: mover para fora da área sincronizada tira o arquivo do backup."""
    def synced(p: Path) -> bool:
        return any("onedrive" in part.lower() for part in p.parts)

    flags = [w for w in cfg.watch if synced(w)]
    if flags and not synced(cfg.base_dir):
        return ["Atenção: há pastas vigiadas dentro do OneDrive, mas o destino fica fora dele. Os arquivos "
                "organizados deixariam de ser sincronizados. Considere um base_dir dentro do OneDrive."]
    return []


def print_plan(plan: Plan, home: Path, details: bool, out=print) -> None:
    files, renames = plan.files, plan.renames
    if not plan.moves:
        out("Nada para organizar agora.")
    if files:
        out(f"\nARQUIVOS A MOVER ({len(files)})")
        grouped: dict[str, list] = defaultdict(list)
        for mv in files:
            grouped[mv.rule].append(mv)
        shown = 0
        for rule, items in sorted(grouped.items(), key=lambda kv: -len(kv[1])):
            total = sum(i.size for i in items)
            where = "DocFlow (OCR + classificação)" if items[0].docflow else _short(items[0].dest_dir, home)
            out(f"  {rule}: {len(items)} arquivo(s), {_human(total)}  ->  {where}")
            for mv in items:
                if details or shown < 25:
                    out(f"      {mv.src.name}")
                    shown += 1
        if not details and len(files) > 25:
            out(f"      ... e mais {len(files) - 25} (use --details para ver todos)")
    if renames:
        out(f"\nPROJETOS A RENOMEAR ({len(renames)})  — só o nome da pasta; o conteúdo não é tocado")
        for mv in renames:
            out(f"  {mv.src.name}  ->  {mv.new_name}")
    if plan.skipped:
        out("\nDEIXADOS EM PAZ")
        for reason, n in plan.skipped.most_common():
            ex = ", ".join(plan.examples.get(reason, []))
            out(f"  {n:>3}  {REASONS.get(reason, reason)}" + (f"   (ex.: {ex})" if ex else ""))


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="docflow-desk", description="Organiza as pastas do seu computador com "
                                 "segurança (Windows e Linux). Nunca apaga, nunca sobrescreve.")
    ap.add_argument("--version", action="version", version=f"docflow-desk {__version__}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", metavar="ARQUIVO", help="usa outro desk.yaml em vez do padrão do sistema")
    common.add_argument("--folder", action="append", metavar="CAMINHO", help="usa só esta pasta (pode repetir)")
    common.add_argument("--dest", metavar="CAMINHO", help="muda a pasta de destino")
    common.add_argument("--details", action="store_true", help="mostra todos os itens do plano")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("plan", parents=[common], help="simula (padrão)")
    p_apply = sub.add_parser("apply", parents=[common], help="organiza de verdade")
    p_apply.add_argument("--yes", "-y", action="store_true", help="não pede confirmação")
    p_undo = sub.add_parser("undo", parents=[common], help="desfaz um lote")
    p_undo.add_argument("batch", nargs="?", help="identificador do lote (padrão: o último)")
    sub.add_parser("history", parents=[common], help="lista os últimos lotes")
    sub.add_parser("run", parents=[common], help="roda em segundo plano")
    sub.add_parser("info", parents=[common], help="mostra o sistema detectado e a configuração")
    for name in ("install", "uninstall"):
        p = sub.add_parser(name, parents=[common], help="início automático")
        p.add_argument("--print", dest="print_only", action="store_true", help="só mostra os comandos")
    return ap


def _apply_overrides(cfg: Config, args, plat: Platform, out) -> Config | None:
    if args.folder:
        watch = []
        for p in args.folder:
            path = Path(p).expanduser().resolve()
            reason = validate_root(path, cfg.home, plat)
            if reason:
                out(f"Pasta recusada '{path}': {reason}.")
                return None
            watch.append(path)
        cfg = replace(cfg, watch=tuple(watch))
    if args.dest:
        base = Path(args.dest).expanduser().resolve()
        reason = validate_root(base, cfg.home, plat)
        if reason:
            out(f"Destino recusado '{base}': {reason}.")
            return None
        cfg = replace(cfg, base_dir=base)
    if any(path_key(w) == path_key(cfg.base_dir) for w in cfg.watch):
        out("A pasta de destino não pode ser a mesma pasta vigiada.")
        return None
    return cfg


def main(argv: list[str] | None = None, out=print, plat: Platform | None = None) -> int:
    args = _build_parser().parse_args(argv)
    cmd = args.cmd or "plan"
    if not hasattr(args, "config"):
        args.config = args.folder = args.dest = None
        args.details = False
    plat = plat or Platform()
    home = plat.home()

    if cmd in ("install", "uninstall"):
        fn = service.install if cmd == "install" else service.uninstall
        return fn(plat, home, print_only=args.print_only, out=out)

    try:
        cfg = load_config(args.config, plat=plat, home=home)
    except ConfigError as exc:
        out(str(exc))
        return 2
    cfg = _apply_overrides(cfg, args, plat, out)
    if cfg is None:
        return 2

    state_dir = plat.state_dir(home)
    if cmd == "info":
        return _info(cfg, plat, state_dir, out)

    journal = Journal(state_dir / "journal.db")
    org = Organizer(cfg, journal, plat=plat)

    if cmd == "history":
        batches = journal.recent_batches()
        if not batches:
            out("Nenhum lote registrado ainda.")
        for b in batches:
            out(f"  {b['id']}   movidos: {b['done'] or 0}   desfeitos: {b['undone'] or 0}   falhas: {b['failed'] or 0}")
        return 0

    if cmd == "undo":
        res = org.undo(args.batch)
        if not res.batch_id:
            out("Não há nada para desfazer.")
            return 0
        out(f"Lote {res.batch_id}: {res.restored} restaurado(s), {res.missing} não encontrado(s), "
            f"{res.blocked} bloqueado(s).")
        if res.renamed_on_restore:
            out(f"  {res.renamed_on_restore} voltaram com outro nome porque o original estava ocupado.")
        return 0

    if cmd == "run":
        lock = service.SingleInstance(state_dir / "desk.lock")
        if not lock.acquire():
            out("O DocFlow Desk já está rodando para este usuário.")
            return 1
        service.setup_logging(state_dir)
        stop = threading.Event()
        svc = BackgroundService(org, stop)
        svc.start()
        out(f"DocFlow Desk em segundo plano ({plat.label}, {'SIMULAÇÃO' if cfg.dry_run else 'REAL'}). Ctrl+C para parar.")
        try:
            while not stop.wait(1):
                pass
        except KeyboardInterrupt:
            stop.set()
        finally:
            svc.join()
            lock.release()
        return 0

    plan = org.plan()
    out(f"Sistema:         {plat.label}")
    out(f"Pastas vigiadas: {', '.join(_short(w, cfg.home) for w in cfg.watch)}")
    out(f"Destino:         {_short(cfg.base_dir, cfg.home)}")
    for warning in sync_warnings(cfg):
        out(warning)
    print_plan(plan, cfg.home, args.details, out)

    if cmd == "plan":
        if plan.moves:
            out("\nIsso foi uma SIMULAÇÃO: nada foi movido. Para aplicar: docflow-desk apply")
        return 0
    if not plan.moves:
        return 0
    if not plat.can_apply:
        out(f"\n{plat.label} só permite simulação. Nada foi movido.")
        return 1
    if not args.yes and sys.stdin.isatty():
        if input(f"\nAplicar {len(plan.moves)} alteração(ões)? [s/N] ").strip().lower() not in ("s", "sim", "y"):
            out("Cancelado. Nada foi alterado.")
            return 1
    res = org.apply(plan)
    out(f"\nPronto. Lote {res.batch_id}: {res.moved} movido(s), {res.duplicates} duplicata(s) separada(s), "
        f"{res.renamed} pasta(s) renomeada(s), {res.errors} erro(s).")
    out(f"Para desfazer: docflow-desk undo {res.batch_id}")
    return 0 if not res.errors else 1


def _info(cfg: Config, plat: Platform, state_dir: Path, out) -> int:
    out(f"Sistema detectado:  {plat.label}")
    out(f"Pode mover arquivos: {'sim' if plat.can_apply else 'não (só simula)'}")
    out(f"Pasta pessoal:      {cfg.home}")
    out(f"Modo:               {cfg.mode}")
    out(f"Configuração:       {'; '.join(cfg.sources) or 'padrões embutidos (nenhum desk.yaml encontrado)'}")
    out(f"Arquivo do usuário: {plat.user_config_file(cfg.home)}")
    out(f"Política da empresa:{plat.system_config_file()}")
    out(f"Estado/diário/log:  {state_dir}")
    out(f"Destino:            {cfg.base_dir}")
    for w in cfg.watch:
        out(f"Vigiada:            {w}  ({'existe' if w.is_dir() else 'NÃO existe'})")
    probe = plat.probe(cfg.check_open_files)
    out(f"Verificação de arquivos em uso: {type(probe).__name__}; de pastas: {'sim' if probe.can_check_dirs else 'não'}")
    out(f"Renomear projetos:  {'ligado' if cfg.rename_projects else 'desligado'}")
    out(f"Pasta de entrada do DocFlow: {cfg.docflow_input or '(não configurada)'}")
    return 0
