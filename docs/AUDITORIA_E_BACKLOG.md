# DocFlow Desk — auditoria e backlog

> Documento de trabalho para o repositório `docflow-desk`, separado da
> **Auditoria técnica — revisão 2** do DocFlow de 10/12/2026. A auditoria é
> majoritariamente do DocFlow normal; este arquivo reúne somente a parte do
> Desk e a decisão atual sobre Windows.

## O que é

O DocFlow Desk é um organizador de pastas do computador do usuário, produto
separado do DocFlow de documentos/OCR. Ele nasceu da remoção do organizador
pessoal que estava dentro do motor corporativo (**F-033**, corrigido e
verificado).

Recursos registrados na auditoria:

- detecção do sistema operacional;
- simulação por padrão antes de mover arquivos;
- diário de operações e desfazer;
- política da empresa;
- independência do DocFlow normal: a única ligação possível é opcional, por
  pasta.

## Estado verificado

- Linux: **85 testes aprovados** na auditoria e novamente em 20/12/2026 no
  computador de Vitor.
- Repositório achatado na raiz em 20/12/2026; README, testes e CI passaram a
  valer.
- CI de 20/12/2026:
  - Ubuntu, Python 3.10: aprovado.
  - Ubuntu, Python 3.12: aprovado.
  - Windows, Python 3.10: falhou.
  - Windows, Python 3.12: falhou.
- O código específico de Windows continua **não comprovado**. Na auditoria, o
  Wine travou no ambiente de teste; depois, o CI em `windows-latest` confirmou
  que há falha real a investigar.

Defeito já corrigido e registrado como **N-02**: o Desk guardava a lista de
arquivos abertos entre varreduras e, em modo contínuo, poderia ignorar arquivos
fechados ou mover arquivos abertos depois. A lista passou a ser relida a cada
plano, com cobertura de testes.

## Decisão atual sobre Windows

Vitor desenvolveu o Desk no Linux e não tem máquina Windows. Em 20/12/2026,
decidiu **deixar o CI Windows quebrado por enquanto**, sem criar máquina
virtual só para testar esse código. A correção pode ser retomada se um amigo
com Windows ajudar a reproduzir e validar.

Isso significa, honestamente:

- Linux é a plataforma verificada.
- Windows é plataforma pretendida, mas ainda não validada.
- Não anunciar compatibilidade Windows como pronta antes de CI verde e teste
  manual em uma máquina real.

## Validações futuras — B5 Windows

Quando houver acesso a Windows, validar nesta ordem:

1. Rodar a suíte completa em `windows-latest` e corrigir a causa das falhas.
2. Pastas conhecidas do Windows: Downloads, Área de Trabalho e Documentos.
3. Arquivo em uso/aberto durante a organização.
4. Pastas sincronizadas pelo OneDrive.
5. Agendamento com `schtasks`.
6. Simulação, diário e desfazer em caminhos reais do Windows.
7. Teste manual em pelo menos uma máquina Windows real.

Critério de conclusão do B5: **CI Windows verde e teste manual registrado**.

## Próximos passos sem depender de Windows

- Manter os 85 testes Linux verdes.
- Documentar claramente a limitação atual do Windows no README.
- Evitar prometer suporte Windows enquanto o CI estiver vermelho.
- Se o produto for distribuído, registrar versão, sistema testado e forma de
  desfazer operações.

