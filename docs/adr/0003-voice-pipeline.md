# ADR-0003 — Pipeline vocal : VAD local, ElevenLabs distant

- **Statut** : accepté
- **Date** : 2026-07-28

## Contexte

La voix doit être : streamée, temps réel, sans appui sur Entrée, avec détection
automatique de fin de phrase, et un TTS qui parle pendant que le provider répond.
La spécification impose ElevenLabs pour le STT et le TTS.

## Décision

**Scribe v2 Realtime** (WebSocket) pour le STT, **ElevenLabs TTS streaming** pour
la synthèse, et un **VAD local** en amont du réseau.

### Le VAD est local, et c'est le point important

Scribe v2 Realtime sait segmenter lui-même par VAD côté serveur. Jarvis garde
malgré tout un VAD local, pour trois raisons non substituables :

1. **Ne pas téléverser le silence.** Sans porte locale, un micro ouvert diffuse en
   permanence : coût, et vie privée. Le micro d'un développeur capte la pièce
   entière toute la journée.
2. **Retour visuel immédiat.** Le niveau sonore et l'état « Listening / Speech »
   du panneau gauche doivent réagir à la milliseconde. Un aller-retour réseau ne
   peut pas alimenter un vumètre.
3. **Coupure du barge-in.** Quand l'utilisateur reparle pendant que le TTS parle,
   il faut interrompre la lecture *localement et instantanément*.

Implémentation : `sounddevice` en callback (blocs de 20 ms, PCM 16 kHz mono) →
`webrtcvad` pour la décision voix/silence → machine à états
`SILENCE → SPEECH → TRAILING → COMMIT`. Le commit part après ~700 ms de silence
(configurable). C'est ce commit qui déclenche l'envoi au provider : aucun bouton.

`webrtcvad` est choisi plutôt que Silero : pas de dépendance PyTorch (des
centaines de Mo pour une décision binaire), latence de l'ordre de la
microseconde, et il tourne sur CPU sans modèle à télécharger. Silero reste une
option derrière l'interface `VadStrategy` si la robustesse au bruit devient un
problème mesuré.

### Segmentation : VAD local *et* commit manuel

Le mode de commit ElevenLabs est **manuel**, piloté par notre VAD. On évite ainsi
deux VAD en désaccord — celui du serveur pourrait couper une phrase que le nôtre
considère en cours, produisant des envois fantômes au provider. Une seule
autorité sur « la phrase est finie » : le VAD local.

Les transcripts partiels alimentent l'affichage live ; seul le transcript
committé est envoyé au provider.

### Authentification

`xi-api-key` en en-tête, lue depuis l'environnement ou le keyring — **jamais**
depuis `config.toml`. Les tokens éphémères d'ElevenLabs existent pour les clients
navigateur non fiables ; Jarvis est un process local, l'en-tête directe est le
chemin correct.

### TTS

Le texte à vocaliser est découpé en phrases au fil du flux du provider, et non
mot par mot : la prosodie a besoin d'unités syntaxiques. Le texte reste toujours
affiché — la voix est un canal supplémentaire, jamais le seul.

Lecture via `sounddevice` en sortie (format PCM demandé à l'API) plutôt que par
`mpv`/`ffmpeg` : pas de subprocess à synchroniser pour couper net sur un
barge-in, et `libportaudio` est déjà une dépendance.

Le TTS est **entièrement optionnel et dégradable**. Absence de clé API, coupure
réseau, `Ctrl+M` : la session continue, muette. Le vocal n'est jamais dans le
chemin critique du pilotage de l'agent.

## Conséquences

- Deux WebSockets concurrents, gérés comme des tâches asyncio supervisées avec
  reconnexion à backoff exponentiel.
- Les frontières `SttEngine`, `TtsEngine`, `VadStrategy` sont des protocoles, donc
  testables avec des fausses implémentations et remplaçables par du local
  (`faster-whisper`, `piper`) sans toucher au cœur.
- Coût accepté : dépendance réseau et facturation à l'usage pour la voix.
  Conforme à la spécification, et atténué par la porte VAD locale.
- Le barge-in exige un état partagé entre entrée et sortie audio : la sortie doit
  savoir qu'elle doit s'arrêter. Géré par l'event bus (`VOICE_START` coupe le
  TTS), pas par un appel direct.
