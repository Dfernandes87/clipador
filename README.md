# Clipador

Transforma lives e vídeos em cortes verticais com legenda, capa e texto do post. Roda no seu próprio PC: seus vídeos não vão para nenhum servidor nosso.
Por Diego Fernandes.

## Precisa de

- Windows 10 ou 11, 64 bits
- 8 GB de memória e uns 15 GB livres no disco
- Placa NVIDIA ajuda bastante, mas não é obrigatória. Sem ela, transcrever demora mais.

## Instalar (uma vez)

1. Nesta página, clique em **Code** e depois em **Download ZIP**.
2. Extraia numa pasta simples, como `C:\Clipador`. Não rode de dentro do ZIP nem do OneDrive.
3. Dê dois cliques em **instalar.bat** e espere aparecer **PRONTO!**. Ele baixa o que falta e pode levar vários minutos.

Se o Windows avisar que protegeu o computador, clique em **Mais informações** e **Executar assim mesmo**. Só faça isso se você baixou desta página.

## Usar

1. Dê dois cliques em **abrir-clipador.bat**. O painel abre em `http://localhost:8765`. Deixe a janela preta aberta.
2. Clique em **Novo corte** e cole um link do YouTube, Twitch ou Kick, ou escolha um vídeo.
3. Revise: **A** aprova, **D** descarta, espaço toca.

O primeiro corte demora mais, porque baixa o modelo de voz (até 1,5 GB) e o de recorte da capa (176 MB).

Os cortes ficam em `data\cortes`.

### Qual tipo de conteúdo escolher

- **Podcast / entrevista:** coletiva, mesa-redonda, conversa.
- **Futebol:** jogo e narração.
- **Live / streamer:** jogo com chat ativo.

Live com pouco chat funciona: nesse caso ele decide pelo som e pelo que está sendo falado.

## Chaves (opcional)

Em **Ajustes > Conexões** dá para colocar a sua chave da Groq (transcreve mais rápido; o áudio vai para lá) e a da API do Claude (escolhe trechos e escreve os textos; a transcrição vai para lá). Sem chave, tudo roda no PC. A chave fica só em `data\settings.json`: não mande esse arquivo para ninguém.

## Atualizar

Feche o Clipador, baixe o ZIP de novo e extraia por cima da mesma pasta, substituindo os arquivos. Depois rode o **instalar.bat**. Seus cortes e ajustes continuam, porque a pasta `data` não vem no ZIP.

## Se der problema

- Feche a janela preta e abra o **abrir-clipador.bat** de novo.
- Erro na instalação: mande o `install-log.txt`. Erro usando: mande o `data\clipador-log.txt`.
