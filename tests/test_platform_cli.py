"""Detecção de sistema, locais por SO, CLI e instalação do início automático."""

import os
import sys
import time
from pathlib import Path

import pytest

from docflow_desk import cli, service
from docflow_desk.platform_support import LINUX, OTHER, WINDOWS, Platform, detect_os


def test_detecta_o_sistema_em_que_roda():
    expected = WINDOWS if sys.platform.startswith("win") else LINUX if sys.platform.startswith("linux") else OTHER
    assert detect_os() == expected and Platform().name == expected


def test_so_windows_e_linux_podem_mover():
    assert Platform(WINDOWS).can_apply and Platform(LINUX).can_apply and not Platform(OTHER).can_apply


def test_linux_pastas_seguem_o_idioma_do_sistema(tmp_path):
    (tmp_path / ".config").mkdir()
    (tmp_path / ".config" / "user-dirs.dirs").write_text(
        'XDG_DOWNLOAD_DIR="$HOME/Transferências"\nXDG_DESKTOP_DIR="$HOME/Área de Trabalho"\n', encoding="utf-8")
    p = Platform(LINUX, env={})
    assert p.known_dir("DOWNLOAD", tmp_path) == tmp_path / "Transferências"
    assert p.known_dir("DESKTOP", tmp_path) == tmp_path / "Área de Trabalho"
    assert p.known_dir("DOCUMENTS", tmp_path) == tmp_path / "Documents"      # sem entrada: padrão


def test_locais_de_configuracao_por_sistema(tmp_path):
    w = Platform(WINDOWS, env={"APPDATA": r"C:\Users\ana\AppData\Roaming", "ProgramData": r"C:\ProgramData",
                               "LOCALAPPDATA": r"C:\Users\ana\AppData\Local"})
    assert w.user_config_file(tmp_path).name == "desk.yaml" and "DocFlowDesk" in str(w.user_config_file(tmp_path))
    assert "ProgramData" in str(w.system_config_file()) and "Local" in str(w.state_dir(tmp_path))
    linux = Platform(LINUX, env={})
    assert linux.user_config_file(tmp_path) == tmp_path / ".config" / "docflow-desk" / "desk.yaml"
    assert linux.system_config_file() == Path("/etc/docflow-desk/desk.yaml")
    assert linux.state_dir(tmp_path) == tmp_path / ".local" / "state" / "docflow-desk"


def test_windows_pastas_do_sistema_vem_do_ambiente(tmp_path):
    w = Platform(WINDOWS, env={"SystemRoot": r"C:\Windows", "ProgramFiles": r"C:\Program Files"})
    names = {str(p) for p in w.system_dirs(tmp_path)}
    assert any("Windows" in n for n in names) and any("Program Files" in n for n in names)
    assert any(n.endswith("AppData") for n in names)


def test_windows_atributos_oculto_sistema_e_nuvem():
    w, linux = Platform(WINDOWS, env={}), Platform(LINUX, env={})
    assert w.is_hidden("x.txt", 0x2) and w.is_hidden("x.txt", 0x4) and w.is_hidden(".x", 0)
    assert not w.is_hidden("x.txt", 0x20)
    assert w.is_cloud_placeholder(0x400000) and w.is_cloud_placeholder(0x1000) and not w.is_cloud_placeholder(0x20)
    assert not linux.is_hidden("x.txt", 0x2) and not linux.is_cloud_placeholder(0x400000)


def test_comando_de_autoinicio_windows_e_unidade_systemd(tmp_path):
    cmd = service.windows_install_command(Platform(WINDOWS, env={}), python=r"C:\Python312\pythonw.exe")
    assert cmd[:2] == ["schtasks", "/Create"] and "ONLOGON" in cmd and "docflow_desk run" in " ".join(cmd)
    assert "/F" in cmd and service.windows_uninstall_command()[:2] == ["schtasks", "/Delete"]
    unit = service.systemd_unit("/usr/bin/python3")
    assert "ExecStart=/usr/bin/python3 -m docflow_desk run" in unit and "WantedBy=default.target" in unit


def test_instalar_so_imprime_com_print(tmp_path, capsys):
    out = []
    assert service.install(Platform(LINUX, env={"XDG_CONFIG_HOME": str(tmp_path)}), tmp_path, print_only=True,
                           out=out.append) == 0
    assert not (tmp_path / "systemd").exists() and "systemctl --user" in "\n".join(out)
    assert service.install(Platform(OTHER, env={}), tmp_path, print_only=True, out=out.append) == 2


def test_instancia_unica(tmp_path):
    a, b = service.SingleInstance(tmp_path / "x.lock"), service.SingleInstance(tmp_path / "x.lock")
    assert a.acquire() and not b.acquire()
    a.release()
    assert b.acquire()
    b.release()


# ── CLI de ponta a ponta ─────────────────────────────────────────────────────
@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "Downloads").mkdir(parents=True)
    f = home / "Downloads" / "foto.jpg"
    f.write_bytes(b"x")
    t = time.time() - 3600
    os.utime(f, (t, t))
    monkeypatch.setattr(Platform, "home", lambda self: home)
    # No Windows, known_dir consulta as pastas reais do usuário (SHGetKnownFolderPath);
    # sem este monkeypatch a CLI varreria o Downloads real em vez do tmp_path.
    known = {"DOWNLOAD": home / "Downloads", "DESKTOP": home / "Desktop",
             "DOCUMENTS": home / "Documents"}
    for folder in known.values():
        folder.mkdir(exist_ok=True)
    monkeypatch.setattr(Platform, "known_dir", lambda self, kind, home_arg: known[kind])
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "state"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "cfg"))
    return home, f


def run(args):
    out = []
    code = cli.main(args, out=out.append)
    return code, "\n".join(out)


def test_cli_padrao_simula_e_nao_mexe_em_nada(cli_env):
    home, f = cli_env
    code, text = run([])
    assert code == 0 and "SIMULAÇÃO" in text and "Imagens" in text and f.exists()
    assert not (home / "Organizado").exists()


def test_cli_apply_historico_e_undo(cli_env):
    home, f = cli_env
    code, text = run(["apply", "--yes"])
    assert code == 0 and "Pronto. Lote" in text and not f.exists()
    assert list((home / "Organizado").rglob("foto.jpg"))
    _, hist = run(["history"])
    assert "movidos: 1" in hist
    code, text = run(["undo"])
    assert code == 0 and "1 restaurado" in text and f.exists()


def test_cli_info_mostra_o_sistema_detectado(cli_env):
    code, text = run(["info"])
    assert code == 0 and "Sistema detectado:" in text and Platform().label in text and "Vigiada:" in text


def test_cli_recusa_pasta_perigosa_e_config_invalida(cli_env, tmp_path):
    code, text = run(["plan", "--folder", str(cli_env[0])])
    assert code == 2 and "recusada" in text
    bad = tmp_path / "bad.yaml"
    bad.write_text("mode: xxx\n", encoding="utf-8")
    code, text = run(["plan", "--config", str(bad)])
    assert code == 2 and "inválida" in text


def test_guids_das_pastas_conhecidas_tem_o_layout_binario_do_windows():
    """O Windows espera o GUID em little-endian (Data1/2/3) + 8 bytes. Confere contra uuid.bytes_le."""
    import ctypes
    import uuid
    from docflow_desk.platform_support import _WIN_FOLDER_IDS, make_guid
    for text in _WIN_FOLDER_IDS.values():
        assert bytes(make_guid(text)) == uuid.UUID(text).bytes_le
        assert ctypes.sizeof(make_guid(text)) == 16
    # valores conhecidos da documentação da Microsoft (FOLDERID_Downloads)
    assert _WIN_FOLDER_IDS["DOWNLOAD"] == "{374DE290-123F-4565-9164-39C4925E467B}"


def test_comando_schtasks_tem_aspas_corretas_para_caminhos_com_espaco():
    cmd = service.windows_install_command(Platform(WINDOWS, env={}), python=r"C:\Program Files\Python312\pythonw.exe")
    tr = cmd[cmd.index("/TR") + 1]
    assert tr == r'"C:\Program Files\Python312\pythonw.exe" -m docflow_desk run'
