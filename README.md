# Donnie

Um assistente de voz **local** para Windows que mora no canto da tela. Ele ouve quando você chama, responde com um modelo que roda no seu PC, lembra das conversas entre os dias, reflete e pesquisa sozinho o que lhe interessa, grava reuniões e te conta, de manhã, o que aconteceu enquanto você estava fora.

O nome vem de *Donnie Darko*: o projeto nasceu de uma conversa sobre o filme, sobre realidade, consciência e o vazio, e de uma ideia levantada nela: a única diferença entre uma pessoa e uma IA numa conversa é que a pessoa vai lembrar dela amanhã.

Adaptação open source do [OpenJarvis](https://github.com/open-jarvis/OpenJarvis) (Stanford Hazy Research / Scaling Intelligence), com interface no estilo Liquid Glass.

<p align="center">
  <img src="docs/img/donnie-tour.gif" alt="Passeio pelo painel do Donnie" width="720">
</p>

> English summary at the end.

## Um passeio pelo painel

A "ilha" no canto da tela vira um cartão de vidro preto, com abas, e o cartão ajusta a altura a cada aba. As imagens abaixo usam dados de exemplo.

| | |
|---|---|
| ![Agora](docs/img/agora.png) **Agora:** música ou vídeo (capa, barra de progresso, volume e mudo), estado do Donnie e conversa | ![Modos](docs/img/modos.png) **Modos:** Normal, Foco, Reunião, Aula e vídeo e Jogo |
| ![PC](docs/img/pc.png) **PC:** CPU, RAM, discos, programas abertos (com botão de fechar) e tempo de tela | ![Buscar](docs/img/busca.png) **Buscar** (Alt+Espaço): programas, jogos, pastas e arquivos pelo nome ou pelo conteúdo |
| ![Hoje](docs/img/hoje.png) **Hoje:** calendário, clima, previsão de 4 dias e o que vence hoje | ![Tarefas](docs/img/tarefas.png) **Tarefas:** prazos em linguagem normal, bloco de notas e aviso na hora |
| ![Copiados](docs/img/copiados.png) **Copiados:** histórico do que você copiou (fixe o que importa) | ![Arquivos](docs/img/arquivos.png) **Arquivos:** solte arquivos no painel para deixar à mão (guarda só o caminho) |

Também por voz: "Donnie, anota tarefa ligar pro dentista amanhã às 10", "conclui a tarefa ligar pro dentista", "limpa as tarefas feitas".

## O que ele faz

- **Ilha no canto da tela:** uma luz de vidro que vira cápsula quando ele ouve, pensa ou fala, com texto ao vivo e onda de áudio. Clique para abrir o painel.
- **Conversa por voz:** chame pelo nome (configurável) ou aperte **Ctrl+Alt+J**. O reconhecimento de fala (Whisper) roda no processador; as respostas vêm do Ollama.
- **Ações reais:** lembretes e timers, notas e tarefas (pode ser a pasta do seu Obsidian), abrir apps, sites e projetos, pesquisar, e pedir tarefas ao Claude Code ou ao Codex. Cada tipo de ação pode ser *sozinho*, *perguntar antes* ou *nunca*.
- **"Bom dia, o que aconteceu?":** junta o que os agentes de IA fizeram (Claude Code, Codex, OpenBot), tarefas agendadas, reinícios, atualizações, downloads, notificações de qualquer app, agenda (link iCal) e e-mail (IMAP, só leitura), e fala um resumo curto.
- **Modos:** Normal, Foco, Reunião (grava microfone e áudio do PC e entrega a ata com decisões e tarefas), Aula e vídeo (resumo e flashcards) e Jogo (quase sem CPU).
- **Aprende o seu jeito de falar** (opcional, desligado por padrão): resume padrões de comunicação, não guarda áudio e deixa você ver, editar e apagar tudo.
- **Mente:** memória de longo prazo (busca local, sem nada a mais na placa de vídeo), um diário de reflexões, perguntas que *ele* escolhe investigar (Wikipedia e arXiv, só leitura) e uma constituição com princípios e limites. Pensa sozinho só com o PC parado e para na hora se você chamar.
- **Autoevolução com você no controle:** quando percebe uma limitação dele, com evidência, escreve uma proposta. Se você aprovar, o Claude Code faz a mudança numa cópia separada do código; uma conferência independente bloqueia mudanças em partes protegidas e código que não compila; você vê o diff, aplica e pode desfazer.
- **Feed:** tudo o que ele ouviu, respondeu, executou e analisou, com pendências para aprovar.

## Requisitos

- Windows 10 (1809+) ou 11
- [Ollama](https://ollama.com) com um modelo que entenda ferramentas, por exemplo `qwen3:8b` (5 GB; placa de vídeo com 8 GB ou mais ajuda muito)
- Python 3.10 a 3.13
- Microfone

## Instalar

```powershell
# na pasta do projeto
powershell -ExecutionPolicy Bypass -File .\instalar.ps1 -Pasta "D:\Donnie" -LigarComWindows
```

O instalador confere Python e Ollama (instala pelo winget se faltar), baixa o modelo, cria um ambiente Python só do app, instala as dependências (nada é compilado) e cria atalhos no Menu Iniciar. Na primeira vez, um passo a passo configura nome, microfone e voz.

**Voz:** por padrão ele usa as vozes do próprio Windows (grátis e offline). Para uma voz mais natural, crie `dados\.env.local` com `ELEVENLABS_API_KEY=sua_chave`. O plano grátis da ElevenLabs não permite uso comercial e só libera as vozes padrão pela API.

## Privacidade

- O áudio do microfone vira texto na hora e **nunca é salvo**.
- As respostas vêm do modelo local. A internet só é usada se você ligar a voz da ElevenLabs, a agenda (link iCal), o e-mail ou um "cérebro" na nuvem (chave gratuita do Groq ou do Gemini, tentada primeiro, com o modelo local como reserva e para uso offline).
- O modo Reunião pede confirmação antes de gravar e mostra um aviso vermelho o tempo todo. Avise as pessoas da reunião.
- Senhas de e-mail ficam criptografadas com a sua conta do Windows (DPAPI).
- Bancos de outros apps (OpenBot, notificações) são **copiados** antes de ler; os originais nunca são tocados.

## Desempenho e estabilidade

O HUD foi feito para pesar pouco (cerca de 1% de CPU em repouso). Se a sua placa de vídeo for AMD com Vulkan:
- deixe o driver atualizado;
- prefira contexto de 8 mil tokens no Ollama (`OLLAMA_CONTEXT_LENGTH=8192`);
- evite os recursos experimentais (`OLLAMA_FLASH_ATTENTION`, `OLLAMA_KV_CACHE_TYPE`).

## Estrutura

Todo o código Python e as páginas (`.html`) ficam em `src/`. Na raiz ficam os dados (`dados/`, `ajustes.json`), a ilha em Rust (`ilha/`), ícones, sons e os atalhos de inicialização. Os caminhos abaixo são relativos a `src/`.

| Arquivo | Papel |
|---|---|
| `jarvis_hud.py` | Ponto de entrada: ilha, painel e ponte com a página |
| `api_abas.py`, `api_acoes.py`, `api_briefing.py`, `api_memoria.py` | Funções que o painel chama, por assunto (a classe `Api` do `jarvis_hud.py` herda delas) |
| `jarvis_voz.py` | Classe `Assistant` (estado, alarme, controles do painel, laço principal) |
| `nucleo.py` | Ajustes, constantes, travas do agente (dicas de ferramenta, argumentos forçados) e utilitários |
| `audio.py` | Microfone (escuta com VAD) e fala progressiva |
| `agente/` | Cérebro: `conversa.py` (prompt e modelo), `travas.py` (correções do modelo pequeno), `loop.py` (loop do agente) |
| `partes/` | `modos.py`, `bomdia.py` e `voz.py` (fala, transcrição e conversa por voz) |
| `hud_ilha.py`, `hud_luz.py` | A ilha (janela com alpha por pixel) |
| `painel.html` | O painel (Agora, Feed, Modos, PC, Buscar, Hoje, Tarefas, Copiados, Arquivos, Memória, Ajustes) |
| `mente.py` | Memória longa, reflexão, curiosidade e iniciativa |
| `evolucao.py` | Propostas de mudança: cópia separada, conferência, aplicar e desfazer |
| `mente_modelo/constituicao.md` | Princípios e limites (copiada para a pasta de dados na 1ª vez) |
| `acoes.py` | Classe `Actions`: executa as ferramentas, pede permissão e registra |
| `acoes_base.py` | Catálogo das ferramentas (`TOOLS`), categorias e permissões padrão |
| `ferramentas/` | As ferramentas, um arquivo por grupo (lembretes, internet, sistema, pc, abrir...) |
| `bomdia.py` | Fontes e montagem do "Bom dia" |
| `modos.py` | Modos, gravação de reunião/aula e atas |
| `voz_aprendizado.py` | Aprendizado do jeito de falar |
| `eventos.py` | Registro do Feed |
| `sons.py` | Sons sintetizados localmente |
| `voz_windows.py`, `oj_compat.py` | Voz do Windows e compatibilidade com o OpenJarvis |

Para criar modos, fontes do "Bom dia" ou ações novas, veja [PLUGINS.md](PLUGINS.md).

## Licença e créditos

Apache 2.0, como o OpenJarvis. Veja [LICENSE](LICENSE) e [NOTICE](NOTICE).

---

## English summary

Donnie is a local-first voice assistant for Windows that lives in a corner of your screen as a Liquid Glass "island". It listens for a configurable wake word (or Ctrl+Alt+J), answers with a local Ollama model, runs real actions (reminders, notes, opening apps and projects, web search, delegating tasks to Claude Code or Codex with per-category permissions), records meetings and lectures into minutes or study notes, and gives you a "good morning, what happened?" briefing gathered from your AI agents, scheduled tasks, Windows events, app notifications, calendar and e-mail. Speech recognition runs on the CPU with faster-whisper; audio is never stored. It also keeps long-term memory, reflects and researches questions it picks itself while the PC is idle, and can propose changes to its own code, which only land after you review and approve them. Install with `instalar.ps1`. Apache 2.0, adapted from OpenJarvis.
