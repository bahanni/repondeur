# Responder H

Écoute l'audio de ton PC (réunion, appel, vidéo, cours…). **Auto : affiche une réponse quand une question est posée. Manual : Send affiche un titre et un texte utile, même sans question.**

**Langue :** l'interface est en anglais ; les réponses sont **en anglais ou en français, au choix**, quelle que soit la langue de la question. Les deux petits boutons **FR | EN** (en bas de l'onglet Audio, sur la ligne des réponses dans l'onglet Screen) changent la langue de **toutes** les réponses : audio et analyses d'écran. Le choix s'applique tout de suite (en mode Live, une nouvelle session démarre) et il est gardé au prochain lancement. Le code, lui, n'est jamais traduit. Le titre contient la question reformulée, ou un résumé de ce qui a été dit en mode Manual.

## Démarrage

1. Crée une clé API Gemini gratuite : https://aistudio.google.com/apikey
2. La première fois, double-clique sur **`lancer.bat`** : il installe les dépendances et crée le raccourci **`Responder H`**.
3. Ensuite, ouvre l'app avec le raccourci **`Responder H`** : il passe par `pythonw.exe`, donc **aucune fenêtre noire** (cmd / Terminal) ne s'affiche, même pas un instant. `lancer.bat` marche aussi, mais sa fenêtre cmd apparaît une fraction de seconde.
4. Clique sur **▶ Start** et colle ta clé quand l'application la demande. Elle est enregistrée dans `.env`.

Ou en ligne de commande :

```bash
.venv\Scripts\python.exe app.py
```

Lancée avec `python.exe` dans une console créée juste pour elle (double-clic sur `app.py`…), l'app se relance toute seule avec `pythonw.exe` et la fenêtre noire se ferme. Lancée depuis un terminal que tu as ouvert (cmd, PowerShell), elle y reste, et ses messages restent visibles pour le dépannage.

## Installation sur un nouveau PC

### Ce qu'il faut sur la machine

| Prérequis | Pourquoi | Obligatoire |
|---|---|---|
| **Windows 10 ou 11** | le code appelle l'API Windows (`winreg`, `ctypes`), capture le son en WASAPI et pilote les fenêtres | oui |
| **Python 3.12 ou plus**, option **tcl/tk** cochée | toute l'interface est en Tkinter | oui |
| **Connexion Internet** | les modèles Gemini / ChatGPT sont appelés en ligne | oui |
| **Clé API Gemini** (gratuite) | les réponses — https://aistudio.google.com/apikey | oui |
| **Un périphérique de sortie audio actif** | la capture se branche en *loopback* sur la sortie du PC : sans haut-parleur ni casque actif, il n'y a rien à écouter | oui |
| **Clé API OpenAI** | seulement pour analyser les captures avec les modèles ChatGPT | non |
| **VMware Workstation** | seulement pour VM Desk (écrans, USB, réseau de la VM) | non |

Les bibliothèques Python, elles, sont installées automatiquement depuis `requirements.txt` : `google-genai` (Gemini), `openai` (ChatGPT), `soundcard` + `soundfile` + `numpy` (audio), `pillow` (captures d'écran), `pypdf` (documents du contexte), `pygments` (coloration du code dans les réponses).

### Les deux façons d'installer

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1
```

`install.ps1` **vérifie chaque prérequis avant d'installer** et affiche, pour ce qui manque, la commande exacte qui le corrige (`winget install --id Python.Python.3.12`…). Il crée `.venv`, installe les dépendances, crée `.env` à partir de `.env.example` s'il n'existe pas, et pose les deux raccourcis. Il n'installe aucun logiciel de lui-même et ne touche à rien hors du dossier du projet. À la fin, il distingue ce qui **bloque** le démarrage de ce qui ne prive que d'une fonction (pas de VMware → VM Desk indisponible, Responder H marche quand même).

`lancer.bat` (double-clic) fait l'installation minimale — venv, dépendances, raccourcis — puis ouvre l'application. C'est le chemin court quand la machine est déjà en ordre ; `install.ps1` est celui qui explique ce qui ne va pas.

### Clés API

`.env` n'est pas publié (il est dans `.gitignore`). Sur une machine neuve, pars de `.env.example` — ou ne fais rien : l'application demande la clé Gemini au premier **▶ Start**, la clé OpenAI à la première capture envoyée à ChatGPT, et les écrit elle-même dans `.env`.

## Fonctionnement

```
Mode Auto, modèles normaux :
Audio du PC (WASAPI loopback, 16 kHz, conversion en mono après capture)
  └─> détection de voix : un extrait est coupé après 0,7 s de silence
        └─> 1 seul appel Gemini Flash en streaming : transcription + « question ? » + réponse
              ├─ pas de question → le flux est coupé tout de suite, rien ne s'affiche
              └─ question        → la réponse s'affiche au fur et à mesure
```

La capture utilise les canaux du périphérique avant de les mélanger en mono : cela évite le [problème de capture sur un seul canal sous Windows documenté par SoundCard](https://github.com/bastibe/SoundCard#known-issues). Le périphérique par défaut est choisi par son identifiant exact, pour éviter une confusion entre deux sources de même nom.

En **Manual**, un Send accepte aussi une parole très courte, même après une pause. Avec les modèles normaux, le résultat est reçu en JSON et validé avant affichage : transcription, type question/note, titre et corps obligatoires. Un résultat mal formé est redemandé une seule fois ; un échec persistant affiche une erreur au lieu de disparaître comme « no question ».

Pourquoi c'est rapide :
- **un seul appel** : Gemini écoute l'audio directement, il n'y a pas d'étape de transcription séparée ;
- **par défaut : `gemini-3.8-live`** (voir « Mode Live » plus bas). L'audio part en continu et la réponse arrive en ≈ 0,9 s. Les modèles normaux ci-dessous restent au choix, moins chers : `gemini-3.5-flash-lite` répond en 1,1 à 2 s (mesuré le 22/11/2026) ;
- **audio compressé en OGG Opus** : environ 20 Ko au lieu de 200 Ko en WAV. Mesuré : 1,10 s en médiane contre 1,21 s, et plus de pics à 6 s ;
- **connexion gardée ouverte 5 min** (au lieu de 5 s par défaut) et **préchauffée dès que quelqu'un commence à parler** : on économise environ 0,5 s d'ouverture de connexion par question ;
- **secours** : si la réponse n'arrive pas en 2,5 s, ou en cas d'erreur 503, la phrase est renvoyée en parallèle, par défaut au même modèle, car une requête lente est souvent isolée. La première réponse arrivée s'affiche. Si les deux échouent, un dernier essai part sur un autre modèle ;
- **réflexion minimale** (`thinking_level=MINIMAL`, ou `LOW` si le modèle refuse) et **streaming** ;
- les 6 dernières phrases entendues sont envoyées comme contexte, pour comprendre les questions du type « et pour le deuxième point ? ».

## Interface

| Élément | Rôle |
|---|---|
| **Source** | `Audio du PC` = ce que tu entends dans tes haut-parleurs ou ton casque. Tu peux aussi choisir un micro. |
| **Modèle** | **`gemini-3.8-live` par défaut**, le plus rapide (≈ 0,9 s, mais ≈ 0,40 à 0,70 $ pour 30 min). Pour dépenser moins : `gemini-3.5-flash-lite` (≈ 1,1 à 2 s, ≈ 0,05 $ pour 30 min). Pour des réponses plus poussées : `gemini-3.8-flash`, plus lent et souvent surchargé ; le secours prend alors le relais. La liste se complète avec les modèles de ton compte. Si un modèle n'existe pas, l'application bascule seule sur un modèle disponible. |
| **📋 Context** | Ouvre ou ferme le panneau Context (voir plus bas). Le bouton affiche la taille du contexte en tokens. |
| **Auto / Manual** | **Auto** (par défaut) : réponse après chaque pause. **Manual** : rien n'est envoyé tant que tu n'appuies pas sur **Send**. Les pauses ne coupent plus la question, et tout ce qui a été dit depuis le dernier Send part en une seule question (au plus la dernière minute). Le compteur « ✋ 6 s heard » indique ce qui attend. **En Manual, Send affiche toujours un titre puis un corps, même sans question** : ❓ la question et sa réponse, ou 📝 un titre résumant ce qui a été dit et un texte utile (une réponse à dire, ou les points clés). Le mode Auto, lui, n'affiche rien s'il n'y a pas de question. |
| **⚡ Send** (**Ctrl+E**, **↓** ou `Ctrl+Entrée`) | Auto : envoie la phrase en cours sans attendre la pause. Manual : envoie la question. **Pendant l'écoute, Ctrl+E et ↓ marchent depuis n'importe quelle fenêtre.** Ctrl+E est alors réservé à Responder H (l'application active ne le reçoit pas) ; ↓ n'est pas bloquée. |
| **⟲ Reset** | Débloque tout : oublie les phrases en attente et la conversation récente, relance l'écoute (session Live neuve). Garde les réponses affichées, le contexte et les réglages. Celui de l'onglet Screen débloque **en plus** une analyse d'écran coincée. |
| **FR \| EN** | Langue de **toutes** les réponses (audio et écran), quelle que soit la langue de la question. Le même réglage dans les deux onglets. |
| **Transcripts** | Affiche aussi ce qui a été entendu (en gris). |
| **Always on top** | Décoché par défaut : la fenêtre se comporte normalement et tu peux passer d'une fenêtre à l'autre. Coche-le pour la garder au-dessus des autres. |
| **⚙ Settings** | Longueur des réponses, modèle de secours, délai de silence, sensibilité, instructions personnalisées. |

Le point coloré indique l'état : vert = écoute, orange = quelqu'un parle, bleu = Gemini analyse.
Le trait orange du vu-mètre montre le seuil de détection de la voix.

### Contexte

Le contexte audio contient les informations que Gemini doit connaître pour répondre : ton CV, l'offre d'emploi, l'ordre du jour d'une réunion, des notes de cours…

- **Il ne s'affiche plus dans la fenêtre principale**, pour laisser toute la place aux réponses. Le bouton **📋 Context (N tk)** de l'onglet Audio, ou **🗗 Edit** dans l'onglet Screen, ouvre la fenêtre séparée **Responder H — Contexts**, qui contient l'Audio context et l'Image context en grand.
- Tu peux y écrire ou coller du texte, ou cliquer sur **📄 Add a file** (`.txt`, `.md`, `.pdf`, `.docx`, `.csv`, `.json`). Plusieurs fichiers s'ajoutent à la suite.
- Le contexte s'enregistre tout seul pendant que tu écris (dans `contexte.txt`) et s'applique aussitôt. Pour tout effacer, sélectionne tout (Ctrl+A) puis Suppr ; Ctrl+Z annule.
- Le bouton 📋 Context affiche la taille du contexte. Dans l'onglet Screen et dans la fenêtre Contexts, une ligne indique aussi son coût. **Le contexte est renvoyé avec chaque phrase** : un contexte de 2 000 tokens coûte environ 0,06 $ pour 100 phrases avec `gemini-3.5-flash-lite`. Garde seulement l'utile.

### Phrases d'attente (Filler phrases)

Une **phrase d'attente** est **toujours affichée** en grand au-dessus des réponses, par exemple « That's a good question. ». C'est un texte fixe, rien n'est généré. Elle est donc prête avant même que la question soit posée, et tu peux la dire pendant que Gemini prépare la réponse. Elle ne disparaît jamais. **Elle change seulement quand une nouvelle question est détectée**, avec un petit flash, pour que la prochaine question ait une phrase neuve. Les phrases sans question ne la changent pas.

Pour en choisir une autre : **flèche → / ←** du clavier (phrase suivante / précédente de la liste), ou les boutons **◀ ▶** à droite de la bannière. **Pendant l'écoute (après ▶ Start), les flèches marchent aussi depuis n'importe quelle fenêtre**, par exemple l'application d'appel. La touche n'est pas bloquée : l'application active la reçoit normalement. Seules ← et → sont surveillées, et elles sont ignorées avec Shift, Ctrl, Alt ou Windows (sélection de texte, Win+← pour ranger les fenêtres…). À l'arrêt (■ Stop), les flèches redeviennent normales partout. Dans Responder H, quand tu écris dans le contexte ou dans un champ, elles déplacent normalement le curseur. La liste se modifie dans ⚙ Settings (une phrase par ligne), et la même phrase ne revient pas deux fois de suite.

### Instructions personnalisées (⚙ Settings → Custom instructions)

Les instructions disent **comment** répondre ; le contexte donne les **informations**. Exemples :

- « Je passe un entretien. Réponds à la première personne, comme si c'était moi. »
- « Réponds toujours en français, même si la question est en anglais. »

## Onglet 🖥 Screen (VMware) : captures d'écran

L'application a deux onglets. **🎧 Audio** est l'interface d'origine, inchangée. **🖥 Screen (VMware)** regroupe les **deux traitements** :

1. **Audio processing** : la même Source, le même Model, le même ▶ Start, les mêmes boutons **Auto / Manual** et **⚡ Send**, et le même **Audio context** (= 📋 Context, `contexte.txt`, avec 📄 Add a file et la ligne de taille / coût) que l'onglet Audio (synchronisés : changer l'un change l'autre). L'écoute continue quel que soit l'onglet affiché.
2. **Screen processing** :
   - **Ctrl+S dans VMware** (ou **📸 Capture**) ajoute une capture à la **pile**, sans rien envoyer. Fais-en autant qu'il faut (10 au plus), par exemple un long code en faisant défiler l'écran entre deux Ctrl+S. Les captures en attente s'affichent **en bas de l'onglet**, au-dessus des boutons, même quand « Screen processing » est replié. Les miniatures sont assez grandes pour vérifier la capture et se partagent la largeur pour toutes rester visibles. **Un clic sur une miniature l'ouvre en grand** (clic ou Échap pour fermer). **✖ Clear** vide la pile.
   - **Ctrl+X dans VMware** (ou **📤 Send**) envoie **toute la pile en une seule requête** à l'**IA image**. Elle recolle les captures d'une même page sans répéter les lignes visibles sur deux captures, transcrit l'écran (question, choix A/B/C/D, code, erreur…) et donne la réponse. Ctrl+X sans capture en attente capture l'écran actuel et l'envoie tout de suite.
   - **Code au thème VS Code Dark+** : les blocs de code (énoncé et réponse) s'affichent en Consolas, sur fond `#1e1e1e`, avec les couleurs de VS Code (mots-clés bleus, `if`/`for`/`return` violets, chaînes orange, commentaires verts, fonctions jaunes, types turquoise). Pendant la réception, le texte arrive brut. La mise en forme s'applique dès que la réponse est complète.
   - Les réponses se sélectionnent et se copient directement dans la zone de texte (Ctrl+C).

**Les contextes se modifient uniquement dans la fenêtre Responder H — Contexts.** Dans l'onglet Screen, chaque contexte tient sur une ligne : son titre, **🗗 Edit**, qui ouvre la fenêtre, et **📄 Add a file**. La fenêtre contient les deux contextes en grand, **Audio context** et **Image context**, séparés par une barre réglable. Tu peux la déplacer, par exemple sur un autre écran, et l'agrandir. Tout s'enregistre automatiquement, et sa taille et sa position sont gardées.

**Chaque section a une barre toujours visible**, même repliée, avec l'essentiel :
- **🎧 Audio** : voyant et état (Stopped / Listening / Speech detected / Analyzing…), **barre de niveau audio** avec le seuil en orange, info du mode Manual (« ✋ 4 s heard · press Send »), **▶ Start / ■ Stop** et **⚡ Send Ctrl+E**.
- **🖥 Screen** : **état de l'analyse**, pour avoir un retour : « 📸 2 waiting · Ctrl+X to send » → « ⏳ Sending… / Analyzing with gemini-4-argon… » → « ⏳ Receiving the answer… » → « ✔ Analyzed in 9.4 s · 5,520 tokens · $0.014 · modèle » (ou « ⚠ erreur » en rouge). À droite, **📸 Capture Ctrl+S** et **📤 Send Ctrl+X**.

**Fenêtre étroite** : rien n'est coupé, **▶ Start**, **Send** et **Capture** restent toujours entiers et cliquables. Les barres cèdent du terrain par étapes, selon la place réellement disponible (mesurée, pas devinée) :

1. **large** : tout en entier, `⚡ Send Ctrl+E`, `📸 Capture Ctrl+S`, `📤 Send Ctrl+X`, `▼ Show`, vu-mètre complet ;
2. **serré** : les raccourcis quittent les libellés (`⚡ Send`, `📸 Capture`, `📤 Send`) et le vu-mètre rétrécit ;
3. **au plus étroit** (jusqu'à la largeur minimale, 440 px) : le vu-mètre disparaît — le point coloré suffit à montrer l'état —, les titres perdent leur emoji (`▸ Audio`, `▸ Screen`) et Show/Hide se réduit à sa flèche.

Les rangées de boutons du bas (🗑 Clear captures / ⟲ Reset, et Clear / Copy answer / ⟲ Reset / FR | EN / Transcripts / Always on top dans l'onglet Audio) passent **sur deux colonnes** dès qu'elles ne tiennent plus sur une ligne. Tout revient comme avant, libellés complets, dès que la fenêtre est à nouveau assez large.

**⌨ Q A \ Z** (bouton en bas des deux onglets, ou **Ctrl+Alt+Q** depuis n'importe où, VM comprise) : le mode **touches simples**. Allumé, une seule touche suffit, sans Ctrl :

| Touche seule | = | Action |
|---|---|---|
| **Q** | Ctrl+E | envoie la question audio (*Send*) |
| **A** | Ctrl+S | ajoute une capture |
| **\\** | Ctrl+X | envoie les captures |
| **Z** | Ctrl+Z | autre solution |

Le bouton devient orange quand c'est actif. En échange, **ces quatre touches ne peuvent plus être tapées** tant que le mode est allumé : elles sont interceptées avant la VM, exactement comme Ctrl+S aujourd'hui. Deux exceptions pour ne pas se piéger : elles restent normales **dans Responder H** (sinon impossible d'écrire dans le contexte), et **Ctrl+Alt+Q** rallume ou éteint le mode depuis la VM, même clavier et souris capturés. Les raccourcis Ctrl+E / Ctrl+S / Ctrl+X / Ctrl+Z continuent de marcher dans les deux cas. Le réglage est gardé au prochain lancement (⚙ Settings → *Single keys*).

**Short | Normal | Detailed**, posé à droite sur la barre d'onglets : la longueur des réponses **audio**. C'est le même réglage que « Answer length » dans ⚙ Settings — changer l'un met l'autre à jour. *Short* = 1 à 3 phrases, *Normal* = un court paragraphe (5 phrases au maximum), *Detailed* = une réponse complète et structurée. Le choix est enregistré, s'applique aussitôt au modèle en cours (en mode Live, la session est relancée avec la nouvelle consigne) et ne touche pas aux analyses d'écran, dont le format en trois parties est fixe.

**▼ Show / ▲ Hide** (ou un clic sur le titre) n'affiche que les réglages : Source, Model, Auto/Manual et Audio context pour l'audio, Image AI et Image context pour l'écran. L'état replié ou déplié est gardé au prochain lancement. Les anciennes lignes d'info du bas (taille du contexte image, cumul des coûts) ont été retirées pour laisser la place aux réponses.

En dessous, les réponses, avec un bouton pour choisir l'affichage :
- **⇅ Split zones** : deux zones séparées par une barre qu'on peut faire glisser. **🎧 Gemini answers (audio)** reprend les réponses de l'onglet Audio, **🖥 Screen analyses (image AI)** affiche les analyses d'écran, avec un aperçu de la dernière capture.
- **▭ Shared zone** : une seule zone, réponses audio et analyses d'écran par ordre d'arrivée.

On peut basculer à tout moment : tout l'historique, anciennes réponses comprises, est réaffiché dans la bonne vue. Chaque réponse audio (question → réponse → ⏱) et chaque analyse d'écran forme un bloc qui n'est jamais coupé, même quand les deux arrivent en même temps.

**Les contextes, chacun pour son IA :**
- **📋 Context** (onglet Audio, `contexte.txt`) : lu **seulement par Gemini audio**.
- **🎤 Mic on / Mic off** : active ou coupe le micro de contexte, lu **seulement par Gemini audio** (voir plus bas). Les phrases déjà transcrites restent en mémoire pendant la session.
- **Image context** (onglet Screen, `contexte_image.txt`) : lu **seulement par l'IA image**, par exemple « Examen réseau CCNA : donne d'abord la lettre de la bonne réponse. » Enregistré automatiquement, avec **📄 Add a file** comme le Context audio.

**🎤 Mic on / Mic off** (à côté de **Start** dans les deux barres Audio, ou via ⚙ Settings) : ton **micro** est écouté en plus de l'audio du PC, mais il n'est **jamais répondu**. Les deux sources n'ont pas le même rôle :

| Source | Rôle |
|---|---|
| 🔊 **Audio du PC** | C'est elle qui **pose les questions**. Une question entendue → une réponse. Rien ne change. |
| 🎤 **Ton micro** | **Contexte seulement.** Ce que tu dis est transcrit et donné à l'IA pour qu'elle sache de quoi on parle, ce que tu as déjà répondu et sur quoi tu travailles. Jamais de réponse à ce que tu dis. |

**L'audio du PC est prioritaire.** Si les deux parlent en même temps, l'extrait du micro est **jeté** : la question du PC passe seule. C'est indispensable, parce que ton micro entend aussi tes haut-parleurs — sans cette règle, la même phrase arriverait deux fois, une fois comme question et une fois comme contexte. Le chevauchement est mesuré sur toute la durée de l'extrait, avec 0,4 s de marge.

Les 10 dernières phrases dites au micro sont gardées et envoyées avec chaque question, sous un en-tête qui dit clairement à l'IA de ne jamais y répondre. **Elles ne s'affichent pas** : c'est toi qui les as dites, la zone des réponses reste réservée aux réponses. Seule la ligne d'état compte ce qui est entré dans le contexte (`🎤 context: 6 lines of what you said`). Le contexte n'est renvoyé que **2,5 s après** la dernière phrase — en mode Live, chaque envoi relance la session, autant ne pas la couper à chaque mot. La transcription utilise `gemini-3.5-flash-lite`, le modèle le moins cher : mesuré à **1,2 s et 0,00014 $ pour 8 s de parole**, soit ≈ 0,06 $ par heure de parole continue. Le micro ne tourne que pendant l'écoute (▶ Start) et le périphérique se choisit dans ⚙ Settings.

**Lien entre les deux :** Gemini audio lit **toujours** les 5 dernières analyses d'écran (ce n'est pas une option). Quand une question est posée à l'oral, par exemple « quelle est la bonne réponse à l'écran ? », Gemini répond à partir de ce que l'IA image a lu. Sans capture, Gemini fonctionne exactement comme avant. En mode Live, la session est relancée avec le nouveau contexte (jamais pendant une réponse en cours).

| Élément | Rôle |
|---|---|
| **Image AI** | Modèle qui lit l'image. Gemini (même clé) : **`gemini-4-argon` par défaut**, puis `gemini-3.8-flash`, `gemini-pro-latest`, `gemini-3.1-pro-preview`, `gemini-3.5-flash`. ChatGPT (clé OpenAI) : `gpt-6.2-astra` (le plus puissant), `gpt-6.2-sol`, `gpt-6.1-terra`. La liste se complète avec les modèles de ton compte. Si le modèle Gemini choisi est introuvable ou fermé sur ta clé, l'analyse repart toute seule sur `gemini-3.8-flash`. |
| **📸 Capture / Ctrl+S** | Ajoute à la pile une capture de la fenêtre VMware, même si elle est derrière une autre fenêtre (sans Responder H par-dessus). Si VMware est réduit ou fermé : écran entier. |
| **📤 Send / Ctrl+X** | Envoie la pile en une requête. Si tu envoies encore pendant une analyse, l'envoi suivant attend son tour. |
| **Image context** | Ce que l'IA image doit savoir pour lire l'écran. Au premier lancement, il contient un texte en anglais : « exercices de programmation (surtout Python ou C++, parfois Java, C, JavaScript, SQL…) à résoudre ou corriger, code complet d'abord, puis une ligne par correction et la complexité ». Il est modifiable, et si tu le vides, il reste vide. L'IA image reçoit aussi ses 2 analyses précédentes, pour un exercice qui continue sur l'écran suivant. Elle ne lit pas le 📋 Context audio. |
| **Clé OpenAI** | Pour les modèles ChatGPT (https://platform.openai.com/api-keys). Elle est **demandée à la première capture** envoyée à un modèle GPT, et enregistrée dans `.env` (`OPENAI_API_KEY`). Pour la remplacer, modifie cette ligne du fichier `.env`. |
| **⟲ Reset** (en bas) | Débloque les **deux** traitements quand un modèle ne répond plus : l'audio (phrases en attente, conversation récente, session Live neuve) **et** l'IA image (une analyse « ⏳ Analyzing… » qui ne finit jamais est oubliée, sa réponse tardive est ignorée). Les réponses affichées, les contextes et les réglages sont gardés. |
| **🗑 Clear captures** | Oublie les captures : Gemini ne les voit plus. Le bouton **Clear** de l'onglet Audio efface les réponses audio (dans les deux onglets), pas les analyses d'écran. |

**Ctrl+S et Ctrl+X** sont interceptés **depuis n'importe quelle fenêtre** quand l'option *⚙ Settings → Ctrl+S / Ctrl+X → « Capture and send from ANY window »* est cochée : tu captures et tu envoies sans avoir à revenir dans VMware ni dans Responder H. **En échange, Enregistrer (Ctrl+S) et Couper (Ctrl+X) ne marchent plus nulle part** tant que Responder H est ouvert — décoche l'option pour les retrouver. Décochée (réglage d'origine), les deux raccourcis ne sont pris que **quand une fenêtre VMware est au premier plan** (`vmware.exe`, `vmplayer.exe`, `vmrc.exe`, `vmware-view.exe`) : la VM ne les reçoit pas. **Couper (Ctrl+X) et Enregistrer (Ctrl+S) ne marchent donc plus à l'intérieur de la VM** : utilise le clic droit ou le menu de l'application dans la VM. Partout ailleurs (Word, éditeur…), Ctrl+S et Ctrl+X gardent leur rôle normal, et dans les champs de contexte de Responder H, Ctrl+X coupe toujours le texte. Les raccourcis marchent dès que l'application est ouverte, même sans ▶ Start.

**L'agent image est spécialisé dans les exercices de code** : il repère le langage (Python, C++, C, Java, C#, JavaScript, SQL, Bash…), garde les signatures imposées, corrige **tous** les bugs d'un code fourni, donne la sortie exacte pour un « What is the output? » et la bonne lettre pour un QCM.

**Sa réponse va droit au but** : l'énoncé n'est jamais recopié — tu l'as déjà sous les yeux — et tout est écrit **à la première personne**, comme si c'était toi qui expliquais ton code à voix haute (« I create… », « je vérifie… »). Trois parties :

1. **PROBLÈME** — en commentaires seulement : ce qui est demandé, puis la **marche à suivre, une étape numérotée par ligne**. Aucun code ici.
2. **SOLUTION** — **une seule**, la meilleure : le code complet, prêt à coller, avec **un commentaire court sur chaque instruction**, puis sous le bloc l'explication **ligne par ligne** (« ligne 3 : … »).
3. **ENTRETIEN** — les **questions qu'un jury poserait** sur ce code, chacune avec ta réponse : 3 à 6 questions, dont toujours le coût en temps et en mémoire (Big-O). Typiquement : pourquoi cette approche, que se passe-t-il sur une entrée vide ou énorme, ce que tu changerais à grande échelle, les pièges du langage.

**⌨ Ctrl+Z — la deuxième solution, déjà prête.** Dès que la première réponse s'affiche, l'application **prépare la seconde en silence**, pendant que tu lis. Ctrl+Z l'affiche alors **immédiatement**, sans attendre un nouvel appel, **bascule sur l'onglet 🖥 Screen et fait défiler la vue jusqu'à sa première ligne** — tu lis la deuxième solution depuis son début, sans remonter à la main. Elle s'ouvre sur la différence, en une phrase :

> *« We can also solve it with the standard library: this solution uses `collections.Counter` to tally all words in one call, where the first one used a plain dictionary and a manual for loop. »*

puis reprend les trois parties, et sa partie ENTRETIEN se termine par la comparaison des deux (vitesse, mémoire, lisibilité) et celle que tu défendrais devant le jury.

**Le contexte ne voit que ce qui est affiché.** La deuxième solution préparée d'avance reste de côté : elle n'entre dans le contexte lu par Gemini audio **qu'au moment où tu fais Ctrl+Z**. Tant que tu ne l'as pas demandée, une question posée à l'oral est donc répondue d'après la première solution seulement. Si tu fais Ctrl+Z avant qu'elle soit prête, elle s'affiche dès son arrivée.

Rien n'est recapturé, et le raccourci marche depuis n'importe quelle fenêtre comme Ctrl+S et Ctrl+X — dans les champs de texte de Responder H, il garde son rôle « Annuler ». **Coût** : la préparation d'avance consomme une analyse supplémentaire (≈ 0,03 $) même si tu ne fais jamais Ctrl+Z ; c'est le prix de l'affichage instantané.

Les explications visent un **niveau A2–B1** : phrases courtes, mots de tous les jours, pas de jargon sans une glose de trois mots — le code, lui, reste professionnel. Tout suit le bouton **FR | EN**, y compris les titres de section et **les noms de variables que l'IA invente** ; un nom imposé par l'énoncé ou par une signature est recopié tel quel. **Tout suit le bouton FR | EN** (titre, énoncé relu, explications) : un énoncé dans une autre langue est traduit, le code n'est jamais traduit ni modifié.

**Choix du modèle (mesuré le 28/11/2026)** : 9 modèles Gemini testés sur des exercices en images aux énoncés en français. Exercices faciles : `merge_intervals` en Python et 4 bugs C++. Niveau examen : un évaluateur d'expressions en Python avec 8 tests, une fonction Python à 3 bugs subtils et une recherche binaire C++ à corriger. Le code produit a été exécuté. Tous ont tout réussi sauf `gemini-4-hydrogen` (évaluateur qui plante). Les modèles se distinguent donc par la vitesse : `gemini-4-argon` ≈ 7 à 11 s, `gemini-3.5-flash` 8 à 17 s, `gemini-3.8-flash` 12 à 20 s, `gemini-pro-latest` 12 à 35 s, `gemini-4-carbon` jusqu'à 165 s. Argon est le modèle phare de raisonnement et de code de Google (sorti en octobre 2026).

Coût : une analyse ≈ 5 000 à 6 000 tokens (image en haute résolution + contexte). `gemini-4-argon` coûte 2 $ / 10 $ par million de tokens (entrée / sortie) jusqu'au 30/11/2026, puis 4 $ / 20 $ (relevé le 28/11/2026), soit ≈ 0,02 à 0,04 $ par analyse. Le tarif de `gemini-pro-latest` n'est pas dans `pricing.py` : le compteur affiche alors les tokens sans montant. Tarifs OpenAI par million de tokens (entrée / sortie) : `gpt-6.2-astra` 8 $ / 40 $, `gpt-6.2-sol` 2 $ / 10 $, `gpt-6.1-terra` 1 $ / 5 $.

## Mode Live (`gemini-3.8-live`) : le plus rapide

C'est le **modèle par défaut**. Il n'y a rien à régler. Pour revenir au mode normal, moins cher, choisis un autre modèle dans la liste **Model**.

| | Mode normal (`3.5-flash-lite`) | Mode Live (`gemini-3.8-live`) |
|---|---|---|
| Envoi de l'audio | toute la phrase, une fois finie | **en continu**, pendant que la personne parle |
| Réponse après la fin de la question | ≈ 1,1 à 2 s | **≈ 0,8 à 1,4 s** (mesuré le 25/11/2026) |
| Coût pour 30 min (estimation) | ≈ 0,05 à 0,09 $ | **≈ 0,40 à 0,70 $** |

À ces délais s'ajoute dans les deux modes le **silence avant envoi** (700 ms par défaut, 500 ms conseillé en Live).

Comment ça marche :
- Les modèles Live ne savent répondre qu'en voix. On leur demande donc d'appeler une fonction :
  - **`afficher_reponse(question, answer)`** quand il y a une question ;
  - **`no_question`** sinon.
  Le texte arrive ainsi directement, **sans aucune voix générée**, ce qui évite de payer l'audio en sortie (12 $/M). La température est fixée à **0.2**.
- Le début et la fin de chaque phrase sont signalés par le détecteur de voix de l'application. Les bruits de moins de 0,4 s ne sont pas envoyés.
- La session garde la conversation récente, ce qui aide pour les questions de relance. Elle est **refacturée à chaque phrase** : c'est pourquoi on n'en garde qu'une fenêtre courte, en plus de ton contexte.
- Changer le contexte ou les instructions pendant l'écoute ouvre une nouvelle session (quelques secondes).
- **Coupures de Google** : sans rien recevoir, Google ferme la session au bout de **2 min** (« client inactivity »). L'application envoie donc un **signal de maintien toutes les 30 s**, qui ne coûte rien (0 token, mesuré : session ouverte plus de 6 min). Les autres coupures (environ toutes les 10 min, ou si Internet tombe) sont gérées toutes seules : reconnexion avec le contexte gardé, et renvoi de la question en cours. Si Internet est coupé, l'application réessaie **jusqu'au retour de la connexion**, et l'audio de plus de 8 s est jeté au retour.
- **La parole qui suit une question est retenue jusqu'à la réponse.** En Live, une nouvelle prise de parole interrompt le modèle pendant qu'il répond : la réponse était alors perdue, et « Analyzing… » restait bloqué. C'était le cas quand on appuyait sur Send alors que la personne continuait de parler. Maintenant, la suite est retenue le temps de la réponse (environ 1 s), puis envoyée en accéléré : rien n'est perdu.
- **Réponse à voix haute** : il arrive que le modèle réponde à voix haute au lieu d'appeler `afficher_reponse`. En Auto, l'application affiche la transcription de sa réponse ; s'il dit seulement « pas de question », rien n'est affiché. En Manual, le même audio est confié à un modèle Flash normal pour obtenir un vrai titre et un texte utile. Un appel de fonction incomplet ou un « no_question » en Manual utilise ce même secours. Cette récupération constitue un appel API supplémentaire, inclus dans le compteur.
- **Filet de sécurité** : sans réponse au bout de 8 s, la question est renvoyée dans une session neuve. Si ce second essai échoue aussi, le modèle Flash normal prend le relais avec le même audio. La suite de la parole attend la fin de cette récupération ; plusieurs Send rapprochés sont traités dans l'ordre. Si le secours échoue, une erreur s'affiche et « Analyzing… » est libéré.
- Les phrases d'attente, les flèches ← →, le compteur de coût et les réponses en anglais marchent comme en mode normal.

Le compteur en bas de la fenêtre affiche le coût réel du mode Live (audio en entrée à 3 $/M, contre 0,30 $/M en mode normal). Avec 7,66 $ de crédit, cela fait environ 10 à 20 appels de 30 minutes, contre plus de 100 en mode normal.

## Coût

Sous les réponses, l'application affiche la consommation réelle de la session : le nombre de requêtes, les tokens (comptés par Gemini) et le coût en dollars. Après une minute d'écoute, elle affiche aussi une estimation pour 30 minutes au rythme actuel. Les tarifs sont dans `pricing.py` (relevés le 22/11/2026).

Ce qui est facturé : **une requête par phrase entendue**. Le silence ne coûte rien. Une phrase de 6 s coûte environ 0,0003 $ avec `gemini-3.5-flash-lite`, soit environ 550 tokens de texte, 150 tokens d'audio (25 tokens par seconde) et 30 à 90 tokens de réponse.

Estimation pour **30 minutes** :

| Situation | `gemini-3.5-flash-lite` | avec 2 000 tokens de contexte | `gemini-3.8-flash` |
|---|---|---|---|
| On parle sans arrêt (≈ 300 phrases) | **≈ 0,09 $** | ≈ 0,27 $ | ≈ 0,20 $ |
| On parle la moitié du temps (≈ 150 phrases) | **≈ 0,05 $** | ≈ 0,14 $ | ≈ 0,10 $ |

- Le prix de `gemini-3.8-flash` double le 1er janvier 2027.
- Si le modèle de secours se déclenche, la phrase est facturée une deuxième fois pour ce modèle (le compteur l'inclut).
- **Clé gratuite** (AI Studio sans facturation) : ces modèles sont gratuits, mais le nombre de requêtes par jour est limité (la limite exacte est visible dans AI Studio), et Google peut utiliser les données envoyées pour améliorer ses produits. Le coût affiché est alors théorique.

## Réglages fins

| Problème | Solution |
|---|---|
| Une question reste sans réponse (la personne enchaîne, ou il y a du bruit) | Appuie sur **↓** juste après la question : envoi immédiat. La détection automatique tient compte du bruit de fond (appel bruité, ventilateur, musique douce) : une « pause » signifie un retour au niveau du bruit, pas un silence total. Après 6 s de parole continue, une pause plus courte suffit, et au-delà de 15 s la phrase est envoyée de toute façon. |
| Les questions sont coupées en deux | Augmente **Silence before sending** (1000–1200 ms). |
| La réponse arrive trop tard | Baisse **Silence before sending** à 500 ms : c'est un temps d'attente fixe avant chaque envoi. Regarde sous chaque réponse quel modèle a répondu et en combien de temps. |
| `Gemini 503 … high demand` | Le modèle est surchargé chez Google. Le modèle de secours prend le relais ; sinon choisis un autre modèle. |
| La voix n'est pas détectée | Baisse **Voice detection threshold** (ex. −55 dB). |
| Le bruit de fond déclenche des envois | Monte le seuil (ex. −38 dB). |

Les réglages sont enregistrés dans `settings.json`, le contexte dans `contexte.txt`.

## Vérification locale

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Ces tests utilisent des trames audio synthétiques et des réponses Gemini simulées : aucun appel API ni enregistrement réel. Ils vérifient la capture multicanal, les envois courts, le mode Auto, les titres/réponses en Manual et les secours Live. Le fonctionnement avec les haut-parleurs et le service Gemini doit aussi être vérifié en écoute réelle.

## VM Desk : préparer le poste (application à part)

Raccourci **`VM Desk`** (sans fenêtre noire), à côté de `Responder H`. Il prépare ton poste VMware + Responder H en quatre onglets.

**🏠 Overview** : choix de la VM (bibliothèque VMware), son état, **▶ Start VM / ■ Shut down** (arrêt propre, comme « Arrêter » dans la VM), **▶ Open Responder H**, résumé clavier/souris et réseau, journal d'activité. **🚀 Launch everything & arrange** ouvre ce qui manque (Responder H, VM), attend leurs fenêtres (jusqu'à 90 s), puis les dispose.

**🖥 Screens** : partage d'écran en un clic.
- Choix de l'écran (s'il y en a plusieurs) et de la disposition : **Responder H à gauche · VM à droite**, l'inverse, ou **VM en plein écran + Responder H sur un autre écran** (2 écrans).
- Largeur de Responder H de 20 à 50 % (boutons ¼, ⅓, 40 %, ½). **⅓ = un tiers exact** : sur ton écran 1920×1200, Responder H fait 640×1140 et la VM 1280×1140 (la barre des tâches reste visible).
- Aperçu dessiné de la disposition, placement **au pixel près** (bordures invisibles de Windows 11 compensées, fenêtre agrandie d'abord restaurée).
- **La VM a l'air en plein écran sur sa part.** VMware dessine lui-même son titre, ses menus et ses icônes — vérifié côté Windows : `GetMenu` ne renvoie aucun menu et la fenêtre n'a même pas `WS_CAPTION`, donc **aucun réglage ne peut les supprimer** en mode fenêtré. *Arrange windows now* règle donc la VM à la taille de sa part, puis **remonte la fenêtre de la hauteur de ses barres : elles sortent par le haut de l'écran**. Résultat mesuré sur un écran 2560×1440 avec Responder H à 27 % : image de la VM **1869 × 1386 pile en haut à gauche de sa zone**, plus aucune barre visible. **Un seul clic suffit** : le calage se fait sur la taille que la VM a réellement prise, pas sur celle demandée (vérifié trois fois de suite, écart 0 px sur le coin haut-gauche). Coche **Arrange automatically when VM Desk opens** pour retrouver cette disposition à chaque ouverture. Le bouton **↥ Bars off the screen edge** de la carte 📐 refait ce calage seul. Ce qui reste visible : une bande en bas, le bureau et la barre des tâches du PC — **VMware borne lui-même la hauteur de sa fenêtre à la zone utile** (demandé 1600 px, resté à 1455), donc seul le plein écran, ou le masquage automatique de la barre des tâches de Windows, l'enlève. Deux conditions : la VM doit tourner **et être déverrouillée** (sur l'écran de verrouillage, Windows refuse tout changement de résolution — mesuré : demandé 1869×1392, resté à 2560×1440).
- **Deux écrans d'échelles différentes** (ici portable 1920×1200 à **125 %** et écran externe 2560×1440 à **100 %**) : les deux fenêtres atterrissent au pixel près. Il a fallu pour cela rendre Responder H **per-monitor DPI aware** (`app.py`, `_dpi_aware`) : tant qu'elle se déclarait seulement *system DPI aware*, Windows la redimensionnait en la faisant changer d'écran (demandé 1920+742×1392, obtenu 1537+1125×1392, à cheval sur les deux écrans — mesuré le 29/11/2026). En échange, c'est l'application qui met son interface à l'échelle (`scale_ui` : `tk scaling` + `minsize`), donc le texte garde la même taille apparente qu'avant sur l'écran à 125 %.
- Option « Arrange automatically when VM Desk opens ».
- **📐 VM screen size (for Meet / Teams / Zoom)** : donne à l'**image de la VM** une taille 16/9 fixe, repérée par la **taille de moniteur** que les autres croiront voir — **18″ · 1366×768**, **20″ · 1600×900**, **24″ · 1920×1080**, ou **Max 16:9** (le plus grand qui tient sur l'écran choisi). **Règle à retenir : plus la définition est PETITE, plus tout paraît GRAND chez les autres.** Une VM partagée en 1840×1270 donne un texte minuscule dans Meet ; en **1600×900** (20″) ou **1366×768** (18″), les autres voient un écran normal. C'est la définition qui compte, pas la taille de ta fenêtre : Meet redimensionne de toute façon l'image chez eux.
- **Hide VMware's tab & status bars** (même carte) : VMware empile titre, menus, outils, onglet et barre d'état autour de l'image — **152 px mesurés** sur ce poste. Le bouton cache l'onglet et la barre d'état (~56 px rendus à l'image) en écrivant `pref.ws.session.window0.tabs` et `…statusBar` dans `preferences.ini`, avec sauvegarde. **VMware doit être fermé** (il réécrit ce fichier en quittant) : sinon VM Desk refuse et te le dit. La barre d'outils, elle, se décoche dans **View → Toolbars**, et **Ctrl+Alt+Entrée** (plein écran) les supprime toutes d'un coup. Tu partages ensuite *cette fenêtre VMware* dans l'appel : les autres voient un écran large normal, qui ne change plus de forme. VM Desk vise la zone d'image, pas la fenêtre : il mesure ce que VMware prend autour (chez toi 4 px de large et **152 px de haut** : titre, onglets, barres) et agrandit la fenêtre d'autant. Il faut **1 à 2 s** : c'est Windows *dans* la VM qui change de résolution. Deux conditions : la VM doit tourner, et **VMware → View → Autofit → Autofit Guest** doit être coché (sinon la VM garde sa résolution, et VM Desk te le dit). `1920×1080` ne tient pas sur un écran 1920×1200 avec les barres : pour celui-là, passe VMware en plein écran.

**⌨ Devices** : clavier / souris pour la VM.
- Liste des claviers et souris du PC, avec leur connexion. **USB** : peut aller à la VM. **Intégré / Bluetooth** : reste sur le PC, Windows ne peut pas le donner seul à une VM.
- **→ Give to the VM** : l'appareil USB est donné à la VM **à chaque démarrage**. Il ne marche alors **que dans la VM**, et le PC garde les siens. **← Back to the PC** annule. Trois lignes sont écrites dans le `.vmx` :

  ```
  usb.generic.allowHID = "TRUE"                  (rend claviers et souris visibles)
  usb.quirks.device0   = "0x04d9:0x0006 allow"   (autorise l'auto-connexion de CE clavier)
  usb.autoConnect.device3 = "0x04d9:0x0006"      (le donne à chaque démarrage)
  ```

- **Le `quirk` est indispensable** : sans lui, VMware refuse **par conception** d'auto-connecter un clavier ou une souris, pour ne pas priver le PC de ses entrées. Le journal de la VM affiche alors `Cancelling HID autoconnect` puis `status(0x11)` (le « failed: 17 » de [KB 302762](https://knowledge.broadcom.com/external/article/302762/autoconnecting-a-usb-device-to-a-virtual.html)), et l'appareil reste sur le PC. `usb.generic.allowLastHID` ne change rien à ça : mesuré le 29/11/2026 sur Workstation 26.0.1, le quirk seul suffit, et sans quirk rien ne passe, même avec `allowLastHID`. Un appareil listé pour la VM sans son quirk s'affiche **`VM ⚠ needs the fix`** : resélectionne-le et clique **→ Give to the VM** pour ajouter la ligne manquante.
- **Sécurité** : refus si c'est le dernier clavier ou la dernière souris du PC. Modification seulement VM éteinte (VMware réécrit le `.vmx` en s'arrêtant), avec **sauvegarde** dans `vmdesk/backups/` avant chaque changement. Pour un passage immédiat VM allumée : VMware → VM → Removable Devices → appareil → Connect.
- **`usb.generic.allowLastHID = "TRUE"`** permet à VMware de prendre le **dernier** clavier ou la **dernière** souris du PC. VM Desk ne l'écrit pas, et un bouton le retire s'il traîne dans ton `.vmx` : il n'est pas nécessaire au passage USB, seulement risqué. Le clavier et le pavé tactile du portable, eux, ne sont pas USB (I2C / ACPI) : ils restent au PC quoi qu'il arrive.
- **Isolate PC input from the VM** (expérimental) : écrit dans `preferences.ini` de VMware de ne pas capturer clavier et souris du PC au clic ni à la frappe. VMware doit être fermé. À vérifier dans **Edit → Preferences → Input**, car ces clés ne sont documentées que par la communauté.

**🌐 Network** : la VM sort-elle sur Internet comme le PC ?
- La VM ne peut pas avoir la même adresse **locale** que le PC. Ce qui compte, c'est que les sites voient la **même adresse publique**. C'est le cas en **NAT** : la VM sort par la connexion du PC, VPN compris. Ta VM est en NAT ✔.
- Verdict en couleur. En bridged, la VM est un appareil à part sur le réseau : même adresse publique en général, mais pas avec un VPN sur le PC, et certains réseaux Wi-Fi ou d'entreprise la bloquent. En host-only, pas d'Internet.
- Adresse et passerelle du PC, adresse de la VM (si elle tourne et a les VMware Tools), proxys du PC (Windows, script PAC, WinHTTP, variables), VPN détectés.
- **Check my public IP** (demandé à api.ipify.org seulement quand tu cliques), à comparer avec https://api.ipify.org ouvert dans le navigateur de la VM : les deux doivent être identiques. **Switch the VM to NAT** si besoin (VM éteinte, `.vmx` sauvegardé).

Fichiers : `vmdesk/desk.py` (interface), `vmdesk/layout.py` (écrans, placement), `vmdesk/devices.py` (claviers/souris, API Windows directe : 0,04 s), `vmdesk/network.py` (réseau, proxy, VPN), `vmdesk/vmware.py` (vmrun, `.vmx`, sauvegardes). Réglages dans `vmdesk/settings.json`.

## Groupe Responder H + VM

Responder H et la fenêtre de la VM (VMware) se comportent comme **une seule application** :
- **réduire** l'une (bouton —, Win+↓…) réduit aussi l'autre ;
- **restaurer** l'une (clic dans la barre des tâches, Alt+Tab) restaure l'autre, à sa place et à sa taille ;
- **activer** l'une (clic dedans) remonte l'autre juste derrière, sans lui prendre le focus : les deux passent devant les autres programmes ensemble.

Ça marche dès que Responder H est ouvert, que la VM soit lancée avant ou après. Le mécanisme réagit aux événements de Windows, sans aucune boucle qui tourne. Pour le désactiver : ⚙ Settings → **Window group**. Dans la barre des tâches, chacune garde son propre bouton.

## Icônes

Chaque application a sa propre icône, sur son raccourci, dans sa barre de titre et dans la barre des tâches :
- **Responder H** : bulle de dialogue ambre « H » avec un point vert (écoute), `assets/responder.ico`.
- **VM Desk** : écran partagé ⅓ ambre (Responder H) / ⅔ bleu (VM), `assets/vmdesk.ico`.

Chaque app déclare sa propre identité Windows (AppUserModelID). Elles ont donc chacune leur bouton dans la barre des tâches, au lieu d'être regroupées sous l'icône Python. Pour modifier les icônes, change `assets/make_icons.py` puis lance `.venv\Scripts\python.exe assets\make_icons.py`.

## Fichiers

- `app.py` : interface (Tkinter)
- `audio_capture.py` : capture de l'audio du PC et détection de voix
- `gemini_responder.py` : prompt, appel Gemini en streaming, lecture de la réponse
- `pricing.py` : tarifs Gemini et calcul du coût
- `documents.py` : lecture des fichiers ajoutés au contexte (txt, md, pdf, docx…)
- `global_keys.py` : flèches ← → (phrase d'attente) et ↓ (Send now) depuis n'importe quelle fenêtre pendant l'écoute (crochet clavier Windows, touches non bloquées)
- `live_responder.py` : mode Live (gemini-3.8-live) — audio en continu, réponse texte via la fonction afficher_reponse
- `screen_capture.py` : capture de la fenêtre VMware (PrintWindow, sinon zone de l'écran) et raccourcis Ctrl+S / Ctrl+X (actifs seulement quand VMware est au premier plan)
- `code_view.py` : mise en forme des réponses de l'IA image, blocs de code au thème VS Code Dark+ (Pygments)
- `window_group.py` : groupe Responder H + fenêtre VMware (réduire / restaurer / premier plan ensemble)
- `image_ai.py` : analyse des captures par Gemini ou ChatGPT (streaming), liste des modèles, tarifs OpenAI
- `install.ps1` : installation sur un PC neuf — vérifie les prérequis, crée `.venv`, installe `requirements.txt`, pose les raccourcis
- `lancer.bat` : installation minimale puis lancement de l'application
- `.env.example` : modèle du fichier de clés API (le vrai `.env` n'est jamais publié)
