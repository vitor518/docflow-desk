# DocFlow Desk

Organizador seguro das pastas do computador do usuário (**Downloads, Área de Trabalho e Documentos**) para **Windows e Linux**. O programa descobre sozinho em que sistema está rodando e usa o local, o idioma e as regras certas de cada um.

É um aplicativo **independente**: funciona sem o DocFlow. A única ligação (opcional) é por pasta: uma regra pode mandar PDFs de trabalho para a pasta de entrada do DocFlow, onde o motor faz OCR, classificação e arquivamento. O Desk não usa a API do DocFlow, não envia dados a servidor nenhum e não tem telemetria.

## Garantias

- **Nada é apagado e nada é sobrescrito** (nome repetido ganha `_2`, `_3`...; cópia idêntica vai para `_Duplicatas`).
- **Nunca entra em subpastas**: só arquivos soltos no primeiro nível das pastas vigiadas.
- **Começa só simulando**: `docflow-desk` mostra o plano e não move nada.
- **Tudo é registrado e dá para desfazer** (`docflow-desk undo`).
- Ignora arquivos ocultos, links, downloads em andamento, arquivos recentes, arquivos **em uso**, chaves/segredos (`.pem`, `.kdbx`, `.env`...), atalhos e arquivos temporários do Office (`~$`).
- No Windows ignora também arquivos **só na nuvem** (OneDrive "sob demanda"), para não disparar downloads.
- Recusa pastas do sistema, a pasta pessoal inteira, raízes de unidade e pastas ocultas.
- Em sistemas diferentes de Windows e Linux, **só simula**.

## Instalação

```bash
pip install .                 # Windows e Linux (Python 3.10+)
pip install ".[windows]"      # só se quiser o recurso opcional de renomear pastas de projeto no Windows
```

## Uso

```bash
docflow-desk                  # simula (mostra o plano)
docflow-desk info             # sistema detectado, pastas, arquivos de configuração em uso
docflow-desk apply            # organiza de verdade (pede confirmação)
docflow-desk undo             # desfaz o último lote
docflow-desk history          # últimos lotes
docflow-desk run              # em segundo plano, a cada N minutos
docflow-desk install          # inicia sozinho ao entrar no sistema
```
(também: `python -m docflow_desk ...`)

**Início automático:** Windows usa uma tarefa agendada do usuário ("ao fazer logon", sem precisar de administrador); Linux usa `systemd --user`. `install --print` só mostra os comandos, para a TI revisar.

## Como o sistema é identificado

| | Windows | Linux |
|---|---|---|
| Downloads / Desktop / Documentos | API do sistema (`SHGetKnownFolderPath`), que respeita pastas redirecionadas e o idioma | `~/.config/user-dirs.dirs` (XDG) |
| Arquivo em uso | tentativa de abertura exclusiva (`CreateFileW`) | leitura de `/proc` |
| Oculto | atributos Oculto/Sistema, ou nome iniciado por ponto | nome iniciado por ponto |
| Pastas proibidas | `%SystemRoot%`, `Program Files`, `ProgramData`, `AppData` | `/etc`, `/usr`, `/var`... |
| Configuração do usuário | `%APPDATA%\DocFlowDesk\desk.yaml` | `~/.config/docflow-desk/desk.yaml` |
| Política da empresa (TI) | `%ProgramData%\DocFlowDesk\desk.yaml` | `/etc/docflow-desk/desk.yaml` |
| Diário, log, trava | `%LOCALAPPDATA%\DocFlowDesk` | `~/.local/state/docflow-desk` |

A configuração é em camadas: padrões → política da empresa → arquivo do usuário → seção `enforce:` da política (o usuário não consegue sobrescrever). Veja `desk.example.yaml`.

## OneDrive

Se Downloads/Documentos estão no OneDrive e o destino (`base_dir`) fica fora dele, os arquivos organizados deixam de ser sincronizados. O programa avisa no plano; prefira um `base_dir` dentro do OneDrive.

## Limites conhecidos (leia antes de implantar)

- **O código específico do Windows foi escrito mas não foi executado em um Windows real** (o ambiente de desenvolvimento era Linux). Os caminhos do Windows foram exercitados por testes simulados, e o repositório inclui um CI que roda toda a suíte em `windows-latest`. **Rode esse CI antes de qualquer implantação.** Itens a validar no Windows: pastas conhecidas, detecção de arquivo em uso, atributos de nuvem, `schtasks`.
- Renomear pastas de projeto vem **desligado**; no Windows exige `psutil`. Sem ele, nunca renomeia.
- Antivírus/EDR corporativo pode estranhar um programa que move arquivos; peça à TI para homologar.
- Não faz backup. O "desfazer" depende do diário local e dos arquivos ainda estarem no destino.
- Regras e nomes de pasta de destino padrão estão em português; ajuste em `rules`/`extra_rules`.

## Testes

```bash
pip install -e ".[dev]" && pytest
```

## Estado e plataformas

O DocFlow Desk é um organizador de pastas com simulação por padrão, diário de
operações e desfazer. Ele é um produto separado do DocFlow de documentos.

Linux é a plataforma verificada, com 85 testes automatizados aprovados. O
suporte a Windows está implementado, mas ainda não validado: o CI em
`windows-latest` falhou em 20/12/2026 e a correção aguarda acesso a uma
máquina Windows para reprodução e teste manual.

O backlog detalhado fica em `docs/AUDITORIA_E_BACKLOG.md`.
