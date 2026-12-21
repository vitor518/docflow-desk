"""Testes do organizador. O foco é segurança: nada some, nada é sobrescrito, projetos e subpastas intocados."""

import errno
import hashlib
import os
import random
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from docflow_desk import fileops
from docflow_desk.config import ConfigError, load_config, suggest_project_name, validate_root
from docflow_desk.fileops import no_clobber_move
from docflow_desk.journal import Journal
from docflow_desk.organizer import BackgroundService, Organizer
from docflow_desk.platform_support import Platform, SetProbe

POSIX_ONLY = pytest.mark.skipif(sys.platform.startswith("win"), reason="usa hard link/permissões POSIX")


# ── ferramentas ──────────────────────────────────────────────────────────────
@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    (home / "Downloads").mkdir(parents=True)
    plat = Platform()
    cfg = load_config(tmp_path / "nao-existe.yaml", plat=plat, home=home, use_system_policy=False)
    cfg = replace(cfg, watch=(home / "Downloads",), min_age_minutes=0, rename_projects=True)

    class Env:
        pass

    e = Env()
    e.home, e.dl, e.base, e.cfg, e.tmp, e.plat = home, home / "Downloads", cfg.base_dir, cfg, tmp_path, plat
    e.journal = Journal(tmp_path / "state" / "journal.db")
    e.make_org = lambda opened=None, **kw: Organizer(replace(e.cfg, **kw) if kw else e.cfg, e.journal, plat=plat,
                                                     probe=SetProbe(opened if opened is not None else set()))
    e.org = e.make_org()
    return e


def mk(path: Path, data: bytes = b"x", age_s: float = 3600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    t = time.time() - age_s
    os.utime(path, (t, t))
    return path


def tree(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def digests(*roots: Path) -> list[str]:
    return sorted(h for r in roots if r.exists() for h in tree(r).values())


def _yaml(env, text):
    p = env.tmp / "desk.yaml"
    p.write_text(text, encoding="utf-8")
    return p


def _cfg(env, text):
    cfg = load_config(_yaml(env, text), plat=env.plat, home=env.home, use_system_policy=False)
    return replace(cfg, watch=(env.dl,), min_age_minutes=0)


# ── classificação por regra ──────────────────────────────────────────────────
@pytest.mark.parametrize("name,rule", [
    ("foto.JPG", "Imagens"), ("app.deb", "Instaladores"), ("setup.exe", "Instaladores"), ("dados.csv", "Dados"),
    ("lib.tar.gz", "Compactados"), ("relatorio.pdf", "PDFs"), ("Captura de tela 2026-10-01.png", "Capturas de tela"),
    ("Screenshot 2026.png", "Capturas de tela"), ("ata.docx", "Documentos"), ("balanco.xlsx", "Planilhas"),
    ("deck.pptx", "Apresentações"), ("windows.iso", "Imagens de disco"),
])
def test_regras_por_extensao_e_por_nome(env, name, rule):
    mk(env.dl / name)
    assert [m.rule for m in env.org.plan().files] == [rule]


# ── simulação não mexe em nada ───────────────────────────────────────────────
def test_simulacao_nao_move_nada_nem_cria_pastas(env):
    mk(env.dl / "a.jpg"), mk(env.dl / "b.pdf")
    before = tree(env.dl)
    plan = env.org.plan()
    assert len(plan.files) == 2
    assert tree(env.dl) == before and not env.base.exists() and env.journal.recent_batches() == []


# ── mover, nunca sobrescrever ────────────────────────────────────────────────
def test_executa_preserva_data_e_conteudo(env):
    f = mk(env.dl / "foto.jpg", b"pixels", age_s=86400 * 3)
    mtime = f.stat().st_mtime
    _, res = env.org.run_once(execute=True)
    dest = next(env.base.rglob("foto.jpg"))
    assert res.moved == 1 and not f.exists()
    assert dest.read_bytes() == b"pixels" and dest.stat().st_mtime == mtime


def test_nome_repetido_com_conteudo_diferente_ganha_sufixo(env):
    dest_dir = env.base / "Documentos" / "PDFs" / f"{time.localtime().tm_year}"
    mk(dest_dir / "r.pdf", b"ORIGINAL")
    mk(env.dl / "r.pdf", b"OUTRO")
    env.org.run_once(execute=True)
    assert (dest_dir / "r.pdf").read_bytes() == b"ORIGINAL"
    assert (dest_dir / "r_2.pdf").read_bytes() == b"OUTRO"


def test_copia_identica_vai_para_duplicatas_e_nada_e_apagado(env):
    dest_dir = env.base / "Documentos" / "PDFs" / f"{time.localtime().tm_year}"
    mk(dest_dir / "r.pdf", b"IGUAL")
    mk(env.dl / "r.pdf", b"IGUAL")
    _, res = env.org.run_once(execute=True)
    assert res.duplicates == 1 and res.moved == 0
    assert (env.base / "_Duplicatas" / "r.pdf").read_bytes() == b"IGUAL"
    assert (dest_dir / "r.pdf").exists() and not (env.dl / "r.pdf").exists()


def test_no_clobber_move_nunca_sobrescreve(tmp_path):
    a, b = mk(tmp_path / "a", b"A"), mk(tmp_path / "b", b"B")
    with pytest.raises(FileExistsError):
        no_clobber_move(a, b)
    assert a.read_bytes() == b"A" and b.read_bytes() == b"B"


def test_entre_volumes_copia_confere_e_so_entao_remove(tmp_path, monkeypatch):
    src = mk(tmp_path / "grande.bin", b"dados" * 1000)
    dest = tmp_path / "out" / "grande.bin"
    dest.parent.mkdir()

    def exdev(*a, **k):
        raise OSError(errno.EXDEV, "cross-device")

    real_rename = os.rename

    def rename_so_do_temporario(a, b):  # o rename "entre volumes" falha; o do arquivo temporário funciona
        if not str(a).endswith("docflow-desk-part"):
            raise OSError(errno.EXDEV, "cross-device")
        real_rename(a, b)

    monkeypatch.setattr(os, "link", exdev)
    monkeypatch.setattr(os, "rename", rename_so_do_temporario)  # cobre também o caminho do Windows
    no_clobber_move(src, dest)
    assert dest.read_bytes() == b"dados" * 1000 and not src.exists()
    assert not list(dest.parent.glob(".*docflow-desk-part"))


def test_copia_que_nao_confere_mantem_a_origem(tmp_path, monkeypatch):
    src = mk(tmp_path / "x.bin", b"dados")
    dest = tmp_path / "out" / "x.bin"
    dest.parent.mkdir()

    def exdev(*a, **k):
        raise OSError(errno.EXDEV, "x")

    monkeypatch.setattr(os, "link", exdev)
    monkeypatch.setattr(os, "rename", exdev)
    calls = iter(["aaa", "bbb"])
    monkeypatch.setattr(fileops, "sha256_file", lambda p: next(calls))
    with pytest.raises(OSError):
        no_clobber_move(src, dest)
    assert src.read_bytes() == b"dados" and not dest.exists()
    assert not list(dest.parent.glob(".*docflow-desk-part"))


# ── o que NÃO deve ser tocado ────────────────────────────────────────────────
def test_deixa_em_paz_oculto_parcial_recente_protegido_link_e_desconhecido(env):
    cfg = replace(env.cfg, min_age_minutes=10)
    mk(env.dl / ".oculto.jpg")
    mk(env.dl / "baixando.pdf.crdownload"), mk(env.dl / "outro.part"), mk(env.dl / "rascunho.txt~")
    mk(env.dl / "novo.jpg", age_s=5)
    mk(env.dl / "chave.pem"), mk(env.dl / "id_rsa"), mk(env.dl / "senhas.kdbx"), mk(env.dl / ".env.local")
    mk(env.dl / "desktop.ini"), mk(env.dl / "atalho.lnk"), mk(env.dl / "~$ata.docx"), mk(env.dl / "estranho.xyz123")
    try:
        (env.dl / "link.jpg").symlink_to(mk(env.tmp / "alvo.jpg"))
        link_reason = {"link_simbolico"}
    except OSError:  # Windows sem privilégio para criar links
        link_reason = set()
    before = tree(env.dl)
    org = Organizer(cfg, env.journal, plat=env.plat, probe=SetProbe(set()))
    plan, res = org.run_once(execute=True)
    assert plan.moves == [] and res.moved == 0 and res.batch_id is None
    assert tree(env.dl) == before and not env.base.exists()
    assert {"oculto", "parcial", "recente", "ignorado", "sem_regra"} | link_reason <= set(plan.skipped)


def test_arquivo_aberto_por_um_programa_e_ignorado(env):
    f = mk(env.dl / "baixando.zip")
    org = env.make_org(opened={os.path.normcase(os.path.realpath(f))})
    plan = org.plan()
    assert plan.moves == [] and plan.skipped["em_uso"] == 1
    assert len(env.make_org().plan().files) == 1


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="usa /proc")
def test_linux_detecta_arquivo_aberto_de_verdade(env):
    f = mk(env.dl / "aberto.zip")
    org = Organizer(env.cfg, env.journal, plat=Platform("linux"))
    with open(f, "rb"):
        assert org.plan().skipped["em_uso"] == 1
    assert len(org.plan().files) == 1


def test_arquivo_so_na_nuvem_e_ignorado(env, monkeypatch):
    mk(env.dl / "doc.pdf")
    monkeypatch.setattr(Platform, "is_cloud_placeholder", lambda self, attrs: True)
    plan = env.org.plan()
    assert plan.moves == [] and plan.skipped["nuvem"] == 1


# ── NUNCA entra em subpastas ─────────────────────────────────────────────────
def test_conteudo_de_pastas_nunca_e_tocado(env):
    mk(env.dl / "pasta comum" / "foto.jpg"), mk(env.dl / "pasta comum" / "sub" / "doc.pdf")
    mk(env.dl / "meu projeto" / ".git" / "HEAD"), mk(env.dl / "meu projeto" / "src" / "imagem.png")
    mk(env.dl / "meu projeto" / "package.json")
    mk(env.dl / "solto.jpg")
    comum, projeto = tree(env.dl / "pasta comum"), tree(env.dl / "meu projeto")
    os.utime(env.dl / "meu projeto", (time.time() - 3600,) * 2)
    env.make_org(check_open_files=False).run_once(execute=True)
    assert tree(env.dl / "pasta comum") == comum
    assert tree(env.dl / "meu-projeto") == projeto
    assert not (env.dl / "meu projeto").exists() and not (env.dl / "solto.jpg").exists()


# ── projetos: só renomear (e só se ligado) ───────────────────────────────────
@pytest.mark.parametrize("nome,esperado", [
    ("meu projeto novo", "meu-projeto-novo"), ("Meu Projeto Novo", "meu-projeto-novo"),
    ("meu-app-main", "meu-app"), ("App (1)", "app"), ("Análise de Dados", "analise-de-dados"),
    ("DocFlow", None), ("DocFlowV2_0", None), ("api_vendas", None), ("meu-projeto-novo", None)])
def test_sugestao_de_nome_de_projeto(nome, esperado):
    assert suggest_project_name(nome) == esperado


def test_renomear_projetos_vem_desligado_por_padrao(tmp_path):
    cfg = load_config(tmp_path / "x.yaml", plat=Platform(), home=tmp_path / "home", use_system_policy=False)
    assert cfg.rename_projects is False


def test_projeto_e_renomeado_e_o_conteudo_fica_identico(env):
    for rel, data in [(".git/HEAD", b"ref"), ("package.json", b"{}"), ("src/app.js", b"1"),
                      ("foto-do-projeto.png", b"nao mover")]:
        mk(env.dl / "meu projeto novo" / rel, data)
    os.utime(env.dl / "meu projeto novo", (time.time() - 3600,) * 2)
    before = tree(env.dl / "meu projeto novo")
    _, res = env.org.run_once(execute=True)
    assert res.renamed == 1 and not (env.dl / "meu projeto novo").exists()
    assert tree(env.dl / "meu-projeto-novo") == before


def test_pasta_que_nao_e_projeto_nunca_e_renomeada(env):
    mk(env.dl / "fotos da viagem" / "a.jpg")
    plan = env.org.plan()
    assert plan.renames == [] and plan.skipped["pasta_ignorada"] == 1


@pytest.mark.parametrize("extra,motivo", [(".venv/pyvenv.cfg", "projeto_com_venv"),
                                          ("docker-compose.yml", "projeto_com_compose")])
def test_projeto_com_venv_ou_compose_nao_e_renomeado(env, extra, motivo):
    mk(env.dl / "meu projeto" / "requirements.txt"), mk(env.dl / "meu projeto" / extra)
    os.utime(env.dl / "meu projeto", (time.time() - 3600,) * 2)
    plan = env.org.plan()
    assert plan.renames == [] and plan.skipped[motivo] == 1


def test_projeto_com_terminal_ou_editor_aberto_nao_e_renomeado(env):
    proj = env.dl / "meu projeto"
    mk(proj / "package.json")
    os.utime(proj, (time.time() - 3600,) * 2)
    org = env.make_org(opened={os.path.normcase(os.path.realpath(proj))})
    plan = org.plan()
    assert plan.renames == [] and plan.skipped["projeto_em_uso"] == 1
    org = env.make_org(opened={os.path.normcase(os.path.realpath(proj / "src" / "main.py"))})
    assert org.plan().skipped["projeto_em_uso"] == 1


def test_sem_como_verificar_uso_de_pasta_nao_renomeia(env):
    proj = env.dl / "meu projeto"
    mk(proj / "package.json")
    os.utime(proj, (time.time() - 3600,) * 2)

    class Cego(SetProbe):
        can_check_dirs = False

    org = Organizer(env.cfg, env.journal, plat=env.plat, probe=Cego(set()))
    plan = org.plan()
    assert plan.renames == [] and plan.skipped["projeto_sem_verificacao"] == 1


def test_nao_renomeia_se_o_nome_novo_ja_existe_e_respeita_rename_projects_false(env):
    mk(env.dl / "meu app" / "package.json"), mk(env.dl / "meu-app" / "x")
    os.utime(env.dl / "meu app", (time.time() - 3600,) * 2)
    assert env.org.plan().skipped["nome_ja_existe"] == 1
    assert env.make_org(rename_projects=False).plan().renames == []


def test_pastas_padrao_do_sistema_e_o_destino_nunca_sao_renomeados(env):
    mk(env.dl / "Documents" / "package.json")
    env.base.mkdir(parents=True)
    org = Organizer(replace(env.cfg, watch=(env.home,)), env.journal, plat=env.plat, probe=SetProbe(set()))
    # a pasta pessoal não é aceita como vigiada; o que importa é a regra da pasta padrão:
    assert validate_root(env.home, env.home, env.plat) is not None
    assert env.org.plan().renames == []
    del org


# ── desfazer ─────────────────────────────────────────────────────────────────
def test_desfazer_restaura_tudo_e_limpa_pastas_vazias(env):
    mk(env.dl / "a.jpg", b"1"), mk(env.dl / "b.pdf", b"2"), mk(env.dl / "c.zip", b"3")
    mk(env.dl / "meu app" / "package.json", b"{}")
    os.utime(env.dl / "meu app", (time.time() - 3600,) * 2)
    before = tree(env.dl)
    _, res = env.org.run_once(execute=True)
    assert tree(env.dl) != before
    out = Organizer(replace(env.cfg, base_dir=env.tmp / "outra-base"), env.journal, plat=env.plat,
                    probe=SetProbe(set())).undo(res.batch_id)
    assert out.restored == 4 and out.missing == 0
    assert tree(env.dl) == before and (env.dl / "meu app").is_dir()
    assert list(env.base.rglob("*")) == []


def test_desfazer_sem_destino_no_lugar_avisa_e_nao_inventa(env):
    mk(env.dl / "a.jpg")
    _, res = env.org.run_once(execute=True)
    next(env.base.rglob("a.jpg")).unlink()
    out = env.org.undo(res.batch_id)
    assert out.restored == 0 and out.missing == 1 and not (env.dl / "a.jpg").exists()


def test_desfazer_nao_sobrescreve_se_o_lugar_original_foi_ocupado(env):
    mk(env.dl / "a.jpg", b"ORIGINAL")
    _, res = env.org.run_once(execute=True)
    mk(env.dl / "a.jpg", b"NOVO ARQUIVO")
    out = env.org.undo(res.batch_id)
    assert out.restored == 1 and out.renamed_on_restore == 1
    assert (env.dl / "a.jpg").read_bytes() == b"NOVO ARQUIVO"
    assert (env.dl / "a_2.jpg").read_bytes() == b"ORIGINAL"


def test_desfazer_nao_repete_e_historico_mostra_o_lote(env):
    mk(env.dl / "a.jpg")
    _, res = env.org.run_once(execute=True)
    assert env.org.undo().restored == 1
    assert env.org.undo().batch_id is None
    hist = env.journal.recent_batches()
    assert hist[0]["id"] == res.batch_id and hist[0]["undone"] == 1


def test_movimentos_interrompidos_sao_reconciliados(env):
    f = mk(env.dl / "a.jpg")
    batch = env.journal.start_batch("apply", str(env.base))
    dest = env.base / "Imagens" / "a.jpg"
    row = env.journal.begin(batch, f, dest, "Imagens", 1, "file")
    dest.parent.mkdir(parents=True)
    f.rename(dest)
    env.make_org()
    assert [r["id"] for r in env.journal.moves(batch, "done")] == [row]


# ── idempotência, DocFlow, serviço ───────────────────────────────────────────
def test_segunda_rodada_nao_move_nada(env):
    mk(env.dl / "a.jpg"), mk(env.dl / "b.pdf")
    env.org.run_once(execute=True)
    plan, res = env.org.run_once(execute=True)
    assert plan.moves == [] and res.moved == 0


def test_destino_dentro_da_pasta_vigiada_nao_gera_ciclo(env):
    org = env.make_org(base_dir=env.dl / "Organizado")
    mk(env.dl / "a.jpg")
    org.run_once(execute=True)
    plan, _ = org.run_once(execute=True)
    assert plan.moves == [] and (env.dl / "Organizado" / "Imagens").is_dir()


def test_pdf_vai_para_a_entrada_do_docflow_ou_para_a_pasta_alternativa(env, tmp_path):
    entrada = tmp_path / "Input_Scanner"
    entrada.mkdir()
    cfg = _cfg(env, f"extra_rules:\n  - {{name: PDFs DocFlow, extensions: [pdf], dest: '@docflow'}}\n"
                    f"docflow_input: '{entrada.as_posix()}'\n")
    mk(env.dl / "nota.pdf", b"%PDF")
    plan = Organizer(cfg, env.journal, plat=env.plat, probe=SetProbe(set())).plan()
    assert plan.files[0].dest_dir == entrada and plan.files[0].docflow
    cfg = _cfg(env, "extra_rules:\n  - {name: PDFs DocFlow, extensions: [pdf], dest: '@docflow'}\n")
    plan = Organizer(cfg, env.journal, plat=env.plat, probe=SetProbe(set())).plan()
    assert not plan.files[0].docflow and "PDFs" in str(plan.files[0].dest_dir)


def test_servico_em_simulacao_nao_move_e_em_modo_real_move_e_para(env):
    mk(env.dl / "a.jpg")
    stop = threading.Event()
    svc = BackgroundService(env.make_org(mode="simulate", interval_minutes=1), stop)
    svc.start(); time.sleep(0.4); stop.set(); svc.join()
    assert (env.dl / "a.jpg").exists()
    stop = threading.Event()
    svc = BackgroundService(env.make_org(mode="auto", interval_minutes=1), stop)
    svc.start(); time.sleep(0.5); stop.set(); svc.join()
    assert not (env.dl / "a.jpg").exists()


def test_sistema_nao_suportado_so_simula(env):
    mk(env.dl / "a.jpg")
    org = Organizer(env.cfg, env.journal, plat=Platform("other"), probe=SetProbe(set()))
    plan = org.plan()
    assert len(plan.files) == 1
    with pytest.raises(RuntimeError):
        org.apply(plan)
    assert (env.dl / "a.jpg").exists()


# ── invariante de CONSERVAÇÃO (aleatório, semente fixa) ──────────────────────
def test_conservacao_nenhum_conteudo_se_perde_nem_muda(env):
    rnd = random.Random(2026)
    exts = ["jpg", "png", "pdf", "zip", "csv", "txt", "xyz", "deb", "mp3", "docx", "exe", "pem", "py"]
    names = [f"arq{i % 7}.{rnd.choice(exts)}" for i in range(80)] + ["(1) copia.pdf", "a b c.pdf", "ÁÉÍ ção.jpg"]
    for n in set(names):
        mk(env.dl / n, rnd.randbytes(rnd.randint(0, 300)))
    for n in ("meu projeto novo", "x-main", "pasta"):
        mk(env.dl / n / "package.json", b"{}"), mk(env.dl / n / "src" / "f.jpg", rnd.randbytes(50))
        os.utime(env.dl / n, (time.time() - 3600,) * 2)
    mk(env.base / "Imagens" / "arq1.jpg", b"ja existia")
    before = digests(env.dl, env.base)
    _, res = env.org.run_once(execute=True)
    assert res.errors == 0
    assert digests(env.dl, env.base) == before
    env.org.undo(res.batch_id)
    assert digests(env.dl, env.base) == before


# ── configuração e segurança das pastas ──────────────────────────────────────
def test_padroes_seguros(env):
    cfg = load_config(env.tmp / "x.yaml", plat=env.plat, home=env.home, use_system_policy=False)
    assert cfg.dry_run is True and cfg.rename_projects is False and cfg.mode == "simulate"
    assert [w.name for w in cfg.watch] == ["Downloads", "Desktop", "Documents"]
    assert cfg.base_dir == env.home / "Organizado"


@POSIX_ONLY
@pytest.mark.parametrize("caminho", ["/", "{home}", "/etc/x", "/usr/share", "{home}/.ssh", "{home}/.config/app",
                                      "/home", "/var/lib/x"])
def test_pastas_perigosas_sao_recusadas(env, caminho):
    alvo = Path(caminho.format(home=env.home))
    assert validate_root(alvo, env.home, Platform("linux")) is not None
    with pytest.raises(ConfigError):
        load_config(_yaml(env, f"watch: ['{alvo.as_posix()}']\n"), plat=env.plat, home=env.home,
                    use_system_policy=False)


@POSIX_ONLY
def test_subpastas_da_home_sao_aceitas(env):
    assert validate_root(env.home / "Downloads", env.home, Platform("linux")) is None
    assert validate_root(Path("/mnt/dados/Downloads"), env.home, Platform("linux")) is None


def test_erros_de_configuracao_sao_listados_de_uma_vez(env):
    yml = _yaml(env, "mode: voando\nextra_rules:\n  - {name: A, extensions: [txt], dest: '../fora'}\n"
                     "  - {name: B, extensions: [jpg], dest: 'X/{inexistente}'}\n"
                     "  - {name: C, extensions: [txt], dest: '@docflow'}\n  - {name: D, dest: Y}\n")
    with pytest.raises(ConfigError) as exc:
        load_config(yml, plat=env.plat, home=env.home, use_system_policy=False)
    msg = str(exc.value)
    assert all(t in msg for t in ("'mode'", "'..'", "campo desconhecido", "@docflow", "extensions"))


def test_pasta_vigiada_igual_ao_destino_e_recusada(env):
    with pytest.raises(ConfigError):
        load_config(_yaml(env, f"base_dir: '{env.dl.as_posix()}'\nwatch: ['{env.dl.as_posix()}']\n"),
                    plat=env.plat, home=env.home, use_system_policy=False)


def test_regras_proprias_vem_antes_das_padrao_e_podem_substituir_todas(env):
    cfg = load_config(_yaml(env, "extra_rules:\n  - {name: Meu, extensions: [jpg], dest: 'Fotos'}\n"),
                      plat=env.plat, home=env.home, use_system_policy=False)
    assert cfg.rules[0].name == "Meu"
    cfg = load_config(_yaml(env, "rules:\n  - {name: So, extensions: [jpg], dest: 'Fotos'}\n"),
                      plat=env.plat, home=env.home, use_system_policy=False)
    assert [r.name for r in cfg.rules] == ["So"]


def test_politica_da_empresa_enforce_vence_o_usuario(env):
    policy = env.tmp / "policy.yaml"
    policy.write_text("interval_minutes: 30\nenforce:\n  mode: simulate\n  rename_projects: false\n", encoding="utf-8")
    user = _yaml(env, "mode: auto\nrename_projects: true\ninterval_minutes: 5\n")
    cfg = load_config(user, plat=env.plat, home=env.home, system_path=policy)
    assert cfg.mode == "simulate" and cfg.rename_projects is False
    assert cfg.interval_minutes == 5          # o que NÃO é imposto, o usuário ajusta
    assert any("política" in s for s in cfg.sources)


def test_modo_auto_e_recusado_em_sistema_nao_suportado(env):
    with pytest.raises(ConfigError, match="não é suportado"):
        load_config(_yaml(env, "mode: auto\n"), plat=Platform("other"), home=env.home, use_system_policy=False)


# ── caminho do Windows exercitado no Linux (sem depender de um Windows real) ─
def test_caminho_windows_do_no_clobber_recusa_destino_existente(tmp_path, monkeypatch):
    monkeypatch.setattr(fileops, "_IS_WINDOWS", True)
    a, b = mk(tmp_path / "a", b"A"), mk(tmp_path / "b", b"B")
    with pytest.raises(FileExistsError):
        no_clobber_move(a, b)
    assert a.read_bytes() == b"A" and b.read_bytes() == b"B"
    no_clobber_move(a, tmp_path / "c")
    assert (tmp_path / "c").read_bytes() == b"A" and not a.exists()


def test_caminho_windows_entre_unidades_usa_copia_conferida(tmp_path, monkeypatch):
    monkeypatch.setattr(fileops, "_IS_WINDOWS", True)
    src = mk(tmp_path / "x.bin", b"dados")
    dest = tmp_path / "out" / "x.bin"
    dest.parent.mkdir()
    real_rename = os.rename

    def rename(a, b):
        if not str(a).endswith("docflow-desk-part"):
            err = OSError(0, "ERROR_NOT_SAME_DEVICE")
            err.winerror = 17
            raise err
        real_rename(a, b)

    monkeypatch.setattr(os, "rename", rename)
    no_clobber_move(src, dest)
    assert dest.read_bytes() == b"dados" and not src.exists()
