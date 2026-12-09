# ER Diagrams — Vocabulaire et règles de routage

Document normatif du routage automatique des liens FK. Sert de référence partagée
(utilisateur ↔ assistant) et de spécification pour `_compute_line_offsets`.

Statut : R1 à R12 sont **implémentées** (`scene.py` pour le choix des côtés et
la répartition, `routing.py` pour la recherche de tracé, `relationship_line.py`
pour l'édition manuelle). R3.2 garde son critère provisoire pour le *premier*
choix du L ; c'est R8 qui le corrige quand ce choix bute sur une table.
Restent ouverts : §7.3 (FK non groupées) et §7.4 (séparation des pistes).

Cas de référence :
- diagramme `test` (6 tables, 5 liens), captures avant/après dans `debug/test.png` ;
- diagramme `fact_Incident` (18 tables, 18 liens), rejoué par
  `tests/test_er_routing.py` — c'est lui qui a révélé l'absence de conscience
  des obstacles (trois liens passaient derrière une table).

---

## 1. Vocabulaire

| Terme | Définition |
|---|---|
| **Bord** (edge) | Un des 4 côtés d'une table, vu comme un segment de longueur L |
| **Côté** | Désignation d'un bord : `top`, `bottom`, `left`, `right` |
| **Ancrage** (anchor) | Point exact sur un bord où un lien commence ou finit |
| **Marge** | Distance entre un ancrage et l'extrémité la plus proche de son bord |
| **Pas** | `L / (n + 1)` pour un bord portant n ancrages — l'espacement homogène de référence |
| **Forme** | Géométrie du lien : **droite** (1 segment), **L** (2), **Z** (3, côtés opposés), **U** (3, même côté des deux tables) |
| **Dégagement** | Distance entre un segment et une table étrangère au lien (`CLEARANCE = 6`) |
| **Ligne bloquée** | Ligne auto pour laquelle aucun tracé dégagé n'existe — dessinée en pointillés |
| **Stub** | Court prolongement perpendiculaire sortant d'une table avant de tourner (`GAP = 25`) |
| **Waypoint** | Vertex intermédiaire de `_vertices`, entre `from_pt` et `to_pt` |
| **Jog** | Détour en escalier (2 vertices) inséré dans un segment d'ancrage |
| **Inclusion** | Une plage de bord entièrement contenue dans celle du bord d'en face |
| **Ancrage contraint** | Ancrage dont la position est imposée par une inclusion (R2), et non par la répartition |
| **Couloir** | Espace libre entre deux tables voisines, traversé par un segment |
| **Ligne auto** | `_user_modified = False` — re-routée à chaque rafraîchissement |
| **Ligne modifiée** | `_user_modified = True` — géométrie sauvegardée et restaurée telle quelle, jamais recalculée |

---

## 2. R1 — Hiérarchie des formes

Par ordre de préférence : **droite > L > Z > U**.

Une forme n'est retenue que si elle est *atteignable* et *propre* (R3, R8, R9).
Le Z et le U sont des recours, pas des défauts : ils n'apparaissent que lorsque
ni la droite ni le L ne passent sans traverser une table (R8).

> **Défaut actuel** — `scene.py:227-234` assigne systématiquement des côtés
> **parallèles** (`top`/`bottom` ou `left`/`right`) sur toute paire en diagonale,
> ce qui force un Z. Les 4 liens corrigés du diagramme `test` sont tous dans ce cas.

---

## 3. R2 — Ancrages contraints par inclusion

Quand les plages de deux bords en vis-à-vis se recouvrent et que **l'une est
incluse dans l'autre**, la plage incluse impose son milieu ; l'autre s'aligne
dessus. Le lien est droit et les deux ancrages sont bien placés.

**Exemple** — `dim_WII_Contract_Type` y[347.71 ; 434.71] est inclus dans
`fact_WII_Contract` y[300.60 ; 489.60] :

- Contract_Type est prioritaire → ancrage à son milieu, **y = 391.21**
- fact s'aligne → même y

**Effet de bord** : l'ancrage contraint découpe le bord de fact en sous-segments.
Les ancrages restants se répartissent *à l'intérieur* de ces sous-segments (R4).
Ici →Agency est seul dans [300.60 ; 391.21], donc à son milieu, **y = 345.90**.

---

## 4. R3 — Choix de la forme et du côté

### R3.1 — La droite ne prime que si elle ne dégrade pas la répartition

Un recouvrement partiel autorise géométriquement une droite, mais peut tasser
les ancrages dans les coins. Test :

```
min(marge) / pas  >=  0.5
```

Si le critère échoue sur l'un des deux bords, on abandonne la droite pour un L.

**Exemple** — bord haut de fact (x de -328.86 à -153.86, L = 175). Les deux
liens vers Agency et Client se recouvrent chacun d'environ 50 px sur X, donc
deux verticales droites sont possibles. Elles donneraient :

```
25.04  |———— 125.09 ————|  24.87     droites   → min(marge)/pas = 24.87/58.33 = 0.43  ✗
58.33  |———— 58.33 ————|  58.33      homogène
```

→ rejet, on bascule en L. C'est ce que montre l'image corrigée.

Contre-exemple à conserver — bord gauche de fact (L = 189, 2 ancrages) :

```
45.30  |—— 45.31 ——|  98.39          → min(marge)/pas = 45.30/63.00 = 0.72  ✓
```

L'inclusion (R2) satisfait toujours ce test ; seul le recouvrement partiel est à
vérifier.

### R3.2 — Entre les deux L possibles

Une paire en diagonale admet exactement deux L :
« vertical d'abord » (sortie `top`/`bottom`, arrivée `left`/`right`) et
« horizontal d'abord » (sortie `left`/`right`, arrivée `top`/`bottom`).

Critères, dans l'ordre :

1. **Éviter les couloirs chargés.** Écarter le L dont un segment traverse un
   couloir étroit entre deux tables voisines.
   *Exemple* : Agency finit à x = -278.78, Client commence à x = -203.60 — un
   couloir de 75 px. Le L « vertical d'abord » pour fact→Agency y passerait ;
   le L « horizontal d'abord » sort par la gauche de fact et remonte à x = -366,
   à l'écart. C'est celui retenu.
2. **Côté le moins chargé** de la table (nombre d'ancrages déjà posés).

Conséquence observée sur `test` : la table de fait étale ses liens sur ses côtés
latéraux et garde son sommet dégagé ; les dimensions intermédiaires deviennent
des traversées verticales (entrée `bottom`, sortie `top`), chaque ancrage au
milieu de son bord.

### R3.3 — Côté d'arrivée

La cible est toujours abordée par le côté qui **fait face** à la source.

---

## 5. R4 — Répartition sur un bord

n ancrages sur un bord de longueur L → positions `i × L / (n + 1)`, i de 1 à n.
1 ancrage au milieu, 2 ancrages à 1/3 et 2/3.

La répartition s'applique **par sous-segment**, les sous-segments étant délimités
par les ancrages contraints (R2).

> Déjà implémenté et correct : `scene.py:442-467` (PASS M, `segments_to_fill`
> puis `sub_step = (s_end - s_start) / (m + 1)`). PASS M / PASS S et la
> distribution n'ont pas à être modifiés.

---

## 5bis. R5 — Croisements prohibés

Deux liens ne doivent pas se croiser. L'algorithme ne doit **jamais produire un
croisement** qu'un autre choix valide aurait évité — ce qui contraint à la fois le
choix du L (R3.2) et l'ordre des ancrages sur un bord (R4).

Sur des modèles très denses, un croisement peut devenir géométriquement
inévitable. Ce n'est alors **pas** à l'algorithme de le résoudre par un détour :
c'est à l'utilisateur de repositionner ses tables. Le placement des tables reste
sa responsabilité, le routage celle de l'algorithme.

> Partiellement couvert : le tri par angle (`atan2`) de PASS M
> (`scene.py:396-412`) sert déjà à éviter les croisements entre liens partageant
> un même bord. Il ne couvre pas les croisements entre liens de bords différents.

---

## 5ter. R6 — Orthogonalité et sortie perpendiculaire

Invariant dur, valable pour **toute** géométrie affichée, auto ou restaurée :

1. Chaque segment est aligné sur un axe. **Aucun segment oblique**, jamais.
2. Le premier segment d'un lien est **perpendiculaire au côté d'ancrage** et
   dirigé **vers l'extérieur** de la table. Idem pour le dernier.

Conséquence sur la parité : un lien à côtés **perpendiculaires** (L) a un nombre
**pair** de segments, un lien à côtés **parallèles** (droite, Z) un nombre
**impair**. Une chaîne de waypoints dont la parité ne correspond pas aux côtés
courants ne peut pas être rendue orthogonale.

> **Bug corrigé (2026-08-19)** — `set_waypoints` ne réalignait que les deux
> extrémités de la chaîne restaurée. Des waypoints sauvegardés sous l'ancien
> routage (côtés parallèles, 4 segments) rejoués sur les nouveaux côtés
> perpendiculaires produisaient un segment oblique et un premier segment
> repartant *dans* la table. `_orthogonalize` valide désormais la parité et le
> sens de sortie, aligne toute la chaîne, et rejette celles qui ne peuvent pas
> satisfaire l'invariant — la ligne garde alors sa géométrie auto.

> **Chaîne sans intention utilisateur (2026-08-19)** — une chaîne restaurée qui
> reproduit exactement le tracé auto ne marque plus la ligne `_user_modified`.
> Elle reste donc une *ligne auto* et continue d'être re-routée quand les tables
> bougent, au lieu de se figer sur une géométrie qu'aucun utilisateur n'a voulue.

---

## 5quater. R7 — Auto-référence (boucle)

Une FK qui pointe sur sa propre table (`category.parent_id → category.id`)
n'a pas deux tables à relier : la droite R1 irait d'un bord à l'autre *à
travers* la table, cachée derrière elle, et seuls le rond et la flèche
dépassaient (« juste un point »).

1. Un lien auto-référent n'est **jamais** une droite ni un L : c'est une
   **boucle en U** accrochée à un seul bord, avec ses deux ancrages sur ce bord.
2. Le bord est **latéral** (gauche ou droite) : celui qui fait face au **moins**
   d'autres tables reliées à celle-ci ; droite en cas d'égalité.
3. La boucle sort de `SELF_LOOP_OUT` (40 px) — plus que le stub `GAP` des Z
   pour rester lisible — et ses deux ancrages sont répartis sur le bord par R4
   comme deux ancrages indépendants (jamais maître/esclave), donc adjacents et
   sans croisement avec les autres liens du bord.
4. R6 reste vrai : 3 segments (parité impaire, côtés « parallèles »), sortie
   perpendiculaire vers l'extérieur aux deux bouts.
5. Une boucle retouchée à la main (`_user_modified`) suit sa table **rigidement**
   quand celle-ci bouge : tout dépend d'une seule table, translater la chaîne
   entière est la seule façon de garder la forme choisie hors du corps de la
   table.

> **Bug corrigé (2026-10-08)** — `_init_vertices` prenait le raccourci
> « côtés parallèles + plages qui se recouvrent → segment direct » ; sur une
> même table les deux ancrages tombaient au même point et la ligne se réduisait
> à un point. La scène lui assignait aussi un candidat droite via
> `_straight_candidate(ft, ft)`.

---

## 5quinquies. R8 — Aucun lien ne traverse une table

Un lien qui passe derrière une table se lit comme deux liens vers cette table :
c'est le défaut le plus trompeur, car il fait voir des relations qui n'existent
pas. Invariant : **aucun segment d'un lien auto n'entre dans une table**, ni une
table étrangère (à moins de `CLEARANCE`), ni l'intérieur de ses deux tables.

Le routage de base (R1 à R5) ignore les autres tables. Tout tracé qui en
traverse une est remplacé par le moins coûteux des tracés dégagés, cherchés
dans cet ordre :

1. **Glisser les ancrages** en gardant la forme et les côtés. Le dégagement
   prime alors sur la répartition homogène (R4).
   *Exemple* — `fact_Incident → dim_Site` : le L passait derrière
   `dim_Category_Inc` uniquement parce que son ancrage tombait à pas régulier ;
   remonté de 10 px, il emprunte le couloir libre de 44 px entre les deux tables.
2. **L'autre L.**
   *Exemple* — `fact_Incident → dim_Device_Type` : sortie par le haut du fait
   au lieu de la gauche, où `dim_Contact_Type` faisait écran.
3. **Un Z**, dont le segment médian passe dans l'intervalle entre les deux tables.
4. **Un U**, qui contourne par l'extérieur.
   *Exemple* — `dim_User → dim_Site` : deux tables sont sur le chemin, aucun L
   n'existe ; le lien sort par le haut de `dim_User` et passe au-dessus. Le U
   garde `GAP` de marge autour des tables qu'il contourne quand la place existe.

Une forme plus basse dans la liste ne l'emporte que si elle évite au moins
autant de croisements (R5) qu'elle perd de rangs.

Une droite que l'on avait écartée au profit d'un L (R3.1) ne revient qu'en
tout dernier recours, après le U.

**Ligne bloquée** — quand aucun tracé dégagé n'existe (tables superposées,
table enclavée), le lien garde son tracé de base et est dessiné **en
pointillés**. C'est le signal que le placement des tables est à revoir, ce qui
reste la responsabilité de l'utilisateur (R5).

Les **cadres de groupe ne sont pas des obstacles** : un lien les traverse
librement.

> **Recherche exacte, pas échantillonnée** (`routing.py`). Un tracé se décrit
> par deux ou trois coordonnées. Qu'il touche une table ne change que lorsqu'une
> de ces coordonnées franchit le bord d'une table : ces bords découpent chaque
> plage en cellules de valeurs équivalentes, et il suffit d'essayer une valeur
> par cellule — celle qui s'écarte le moins de l'ancrage réparti.

## 5sexies. R9 — Validité d'un tracé

1. Le coude d'un L est **hors des deux tables**.
2. Le premier et le dernier segment mesurent au moins `MIN_END` (14 px) : la
   place du rond d'origine et de la flèche. En deçà la flèche est plus longue
   que le segment qui la porte.

Un tracé qui viole R9 est traité comme un tracé qui traverse une table (R8).

## 5septies. R10 — Un changement de côté relance la répartition

Quand R8 fait changer un lien de côté, deux bords gagnent ou perdent un
ancrage. La répartition (R4) est refaite avec les côtés imposés, puis R8
revérifie — trois passes au plus. C'est la résolution du point 7.2.

## 5octies. R11 — Ordre d'un faisceau de L

Sur un bord, l'ordre des ancrages suit le **tracé**, pas seulement la direction
de la table d'en face. Un L se replie vers une extrémité du bord : les L qui se
replient du même côté sont **emboîtés**, celui dont le coude est le plus proche
à l'extérieur. Les liens qui partent droit devant gardent le milieu du bord.

> **Bug corrigé** — l'ordre était calculé d'après le centre de la table
> d'arrivée. Trois L partant du même bord vers des tables situées au-dessus
> donnaient deux croisements évitables.

**Extensions (cas `fact_Ritm`).** Trois compléments, après un groupe déplacé en
haut à gauche de sa table de faits :

- *Le coude se lit sur le tracé réel quand il est connu* — lien dévié par R8 (un
  L devenu Z, un U) ou tracé à la main — et non plus seulement d'après la table
  d'en face. Un Z et un L partant du même bord sont ainsi emboîtés entre eux.
- *Les ancrages réservés (R12) participent à l'ordre.* Un ancrage libre se place
  du côté d'un ancrage réservé où son tracé n'a pas à le croiser, au lieu d'être
  réparti au prorata des longueurs. Repli sur le prorata si un tronçon du bord
  devient trop serré (pas < 8 px).
- *Seconde recherche quand le meilleur tracé croise un lien* : R8 ne connaît que
  les tables ; la recherche est relancée avec un candidat de chaque côté des
  liens situés entre les deux extrémités (à 12 px), pour passer sous un lien
  plutôt qu'à travers.

Et pour R8 : un tracé coincé entre des tables au dégagement minimal est légal
mais se lit mal. La forme suivante de la hiérarchie est préférée lorsqu'elle
garde une distance confortable (25 px) de toutes les tables — jamais un U, qui
est par nature un détour.

## 5nonies. R12 — Un bord compte tous ses ancrages

La répartition d'un bord réserve la place de **tous** les ancrages qu'il porte,
y compris ceux qu'elle ne pose pas elle-même :

- l'extrémité « esclave » d'une droite, dont la position est imposée par
  l'autre bord ;
- les ancrages des **lignes modifiées** à la main.

Deux ancrages d'un même bord ne sont jamais à moins de `ANCHOR_SPACING` (12 px).
Une ligne modifiée garde ses ancrages là où l'utilisateur les a laissés quand
sa table bouge.

> **Bugs corrigés** — un L pouvait arriver exactement sur l'ancrage d'une
> droite ; et l'ancrage d'une ligne modifiée retombait au milieu du bord à
> chaque déplacement de sa table, sur celui d'une ligne auto.

---

## 5decies. Édition manuelle — franchir le coin d'une table

Un segment d'extrémité glisse le long de son bord. Tiré **au-delà du coin**, il
s'arrêtait là : impossible de faire passer un lien au-dessus de sa propre
table. Désormais l'accroche **bascule sur le bord adjacent** (gauche/droite ↔
haut/bas), au milieu de ce bord, et le segment de raccord est inséré. Ramener
le segment devant la table refait le chemin inverse.

*Exemple* — le lien `dim_User → dim_Site` sortait par la gauche de `dim_User`.
En montant son segment horizontal au-dessus de la table, l'accroche passe sur
la bordure supérieure et le lien devient un U.

À la restauration, les côtés d'une ligne modifiée sont **déduits de ses
waypoints** (le waypoint voisin d'une table se trouve face à l'un de ses
bords), et non recalculés : une ligne déplacée à la main sur un autre bord a
des côtés qu'aucune règle automatique ne choisirait.

> **Bug corrigé** — les waypoints étaient rejoués un par un. Une chaîne
> incompatible dans son ensemble pouvait être acceptée tronquée, et la ligne se
> figeait sur un tracé que personne n'avait dessiné. La chaîne est maintenant
> appliquée d'un bloc (`apply_fk_midpoints`).

---

L'accroche se pose sur le bord adjacent **juste après le coin franchi** (12 px),
et non au milieu de ce bord : elle suit le coin au lieu de sauter.

**L ramené devant sa table.** Le mouvement inverse vaut aussi pour un simple L :
si l'on glisse son segment libre devant la table de départ (dans l'étendue de
celle-ci), l'accroche bascule sur le bord par lequel ce segment sort et le L
devient une droite. Exemple : `fact_Incident → dim_TimeSlot`, table cible sous
la table de faits, L sortant par la gauche — glisser le segment vertical sous
`fact_Incident` donne une droite bas → haut. Auparavant l'accroche restait sur
le bord latéral et le lien passait derrière sa propre table.

## 5undecies. R13 — Un tracé manuel abîmé par un déplacement repasse en automatique

Un lien modifié à la main est figé : ses waypoints sont enregistrés, ses
accroches suivent leur table (R12), et l'auto-routage n'y touche plus. Ce gel
n'a de sens que tant que le tracé reste celui que l'utilisateur a voulu.

**Repère visuel.** Un lien manuel montre ses coudes : un petit point creux sur
chaque waypoint. Au survol, l'info-bulle ajoute « Tracé manuel — clic droit pour
le réinitialiser ». Sans ce repère, rien n'explique qu'un lien ne bouge plus.

**Règle.** Après le déplacement (ou le redimensionnement) d'une table portant un
lien manuel, celui-ci repasse en automatique si le déplacement l'a laissé *pire
que l'utilisateur ne l'avait* :

- il était dégagé (R8/R9) et ne l'est plus — il traverse une table, ou un de
  ses segments d'extrémité n'est plus valide ;
- ou il croise plus de liens qu'avant (R5).

La référence est l'état du tracé au dernier moment stable : fin d'une édition
manuelle, restauration du diagramme, ou fin du déplacement précédent. Un
croisement que l'utilisateur a dessiné, ou enregistré, ne lui est donc jamais
reproché ; seule une dégradation l'est.

Le verdict attend la fin du geste (bouton de souris relâché) : une table
traînée à travers le diagramme abîme au passage des tracés qui sont de nouveau
bons là où on la pose.

Un tracé manuel resté propre est conservé tel quel. Les boucles (R7) ne sont pas
concernées.

**Poignées.** La poignée d'un segment se place au milieu de sa plus longue
portion non couverte par une table, et non au milieu du segment s'il est sous
une table. Les poignées restent affichées un court instant (0,6 s) après que la
souris a quitté le lien, et tant qu'elle est sur l'une d'elles : une poignée
dessinée par-dessus une table (segment entièrement couvert) reste atteignable.

## 6. Répartition du code

| Zone | Rôle |
|---|---|
| `scene.py` — `_assign_sides` | R1, R2, R3 : forme et côtés de base |
| `scene.py` — `_place_anchors`, `_layout_edge` | R4, R11, R12 : répartition et ordre sur un bord |
| `scene.py` — `_resolve_obstacles` | R8, R9, R10 : détection des tracés fautifs, passes de répartition |
| `routing.py` | Recherche du tracé dégagé — géométrie pure, sans Qt, testable seule |
| `relationship_line.py` — `_switch_end_side` | Bascule d'une accroche sur le bord adjacent |
| `relationship_line.py` — `set_waypoints` / `_orthogonalize` | R6 : validation des waypoints restaurés |

**Coût** — tout le routage auto est refait **une fois** par déplacement de
table (et non une fois par lien attaché à la table). La recherche R8 est mise
en cache par lien et dispose d'un budget de 25 ms par mouvement de souris ; sur
un diagramme très dense, les liens qui n'ont pas eu leur tour sont routés dès
que la souris s'arrête. Mesuré sur `fact_Incident` : 5 ms par mouvement.

---

## 7. Points ouverts

### 7.1 — Conscience des obstacles — **résolu par R8**

*Conservé pour l'historique du raisonnement.* Reste vrai : une droite déjà
dégagée n'est pas re-visée. `fact_Incident → dim_Urgency` passe ainsi dans les
12 px qui séparent `dim_Priority` de `dim_PUDO` sans rien toucher ; R8 ne s'en
mêle pas, et c'est au placement des tables d'élargir ce couloir.

Deux besoins distincts en apparence, **un seul mécanisme** en réalité : un segment
doit pouvoir traverser de l'espace libre sans frôler ni couper une table.

- **Visée d'une droite (R2 en zone dense).** La règle « la plus courte plage
  impose son milieu » est validée **dans le cas simple**. Dès qu'il y a
  encombrement, le milieu ne suffit plus : il faut décaler l'ancrage pour que la
  droite passe *entre* les tables, et non derrière ou par-dessus.
- **Couloirs (R3.2.1).** Écarter un L dont un segment s'engage dans une fente
  étroite entre deux tables.
  *Exemple* : le couloir entre Agency (fin à x = -278.78) et Client (début à
  x = -203.60) fait **75.18 px**. Le L « vertical d'abord » pour fact→Agency y
  monterait puis longerait le flanc d'Agency ; le L retenu sort par la gauche de
  fact et remonte à x = -366, à l'écart.

> Le seuil `2 × GAP` (50 px) d'abord envisagé est **invalidé** : le couloir de ce
> cas fait 75 px, la règle ne l'aurait donc pas rejeté et aurait choisi le mauvais L.
> Le critère est à reconstruire avec la mécanique d'obstacles, pas comme un seuil isolé.

**Cas de test reproductible** — scénario « étoile » (un fait de 180×200 en (0,0),
8 dimensions de 160×110 en couronne). Les 4 dimensions cardinales reçoivent des
liens droits, les 4 diagonales des L, sans aucun croisement. Mais le L vers la
dimension haut-gauche sort du fait par la gauche à y = 27.5 et tourne à
x = -240 : il **empiète de 20 px sur le coin de la dimension de gauche**
(x[-380 ; -220], y[0 ; 110]), sur ses deux segments. Idem par symétrie sur les
trois autres diagonales. C'est précisément ce que la mécanique d'obstacles doit
corriger.

### 7.2 — Ordre d'évaluation — **résolu** (itération de R3.1, puis R10)

R3.1 a besoin du *pas*, donc du nombre d'ancrages par bord, qui dépend lui-même
des côtés choisis — circulaire. Résolution proposée : itérer (côtés provisoires →
comptage → test R3.1 → déclassement des droites invalides → recomptage) jusqu'à
stabilisation, avec un plafond de 2 ou 3 passes.

### 7.3 — FK non groupées entre deux mêmes tables (ouvert)

Avec le regroupement des FK désactivé, plusieurs liens relient la même paire.
Face à face, ils reçoivent la même coordonnée imposée (R2) et se **superposent
exactement** ; en diagonale, leurs L se **croisent** au lieu de s'emboîter
(l'ordre des deux bords est le même, il devrait être inversé sur l'un).
Reproduit par le banc d'audit, non corrigé : le regroupement est actif par défaut.

**Traité en partie (cas `fact_Ritm → dim_TimeSlot`, vue dégroupée).** Les FK
d'une même paire tracées en L sont à égalité sur le critère de R11 (même table
d'en face) et étaient départagées par leur nom *sur les deux bords*, ce qui les
faisait se croiser. Elles sont maintenant rangées : l'ordre sur le bord
d'arrivée reste celui des noms, et l'ordre sur le bord de départ s'en déduit —
celle qui arrive au plus près tourne au plus près. Restent ouverts : les
tracés déviés par R8 et le cas historique des paires de 5 FK et plus.

### 7.4 — Séparation des pistes (ouvert)

Deux liens sans table commune peuvent emprunter le même couloir à la même
coordonnée et se confondre sur une portion. R8 pénalise la superposition quand
il reroute un lien, mais rien ne décale deux tracés de base qui coïncident.

### 7.5 — Limite connue de R8 sur les diagrammes très denses

Un détour évite une table mais peut croiser d'autres liens. Sur des
dispositions aléatoires (test de résistance, pas un usage réel), les liens à
travers une table tombent de 76 % à 0,4 %, mais les croisements augmentent
d'un tiers. Conforme à R5 : un croisement devenu inévitable se résout en
déplaçant une table.

## 8. Historique des décisions

| Date | Décision | Motivation |
|---|---|---|
| 2026-08-19 | Hiérarchie droite > L > Z (R1) | Le Z à 4 segments est illisible quand un L à 2 suffit |
| 2026-08-19 | Inclusion → la plage incluse impose son milieu (R2) | Garantit droite *et* ancrage propre |
| 2026-08-19 | Métrique `min(marge)/pas`, seuil 0.5 (R3.1) | Cible le défaut réel (ancrage tassé dans un coin) ; `max/min` avec seuil 2 aurait cassé le cas Contract_Type qui score 2.17 |
| 2026-08-19 | Couloirs chargés prioritaires sur « côté le moins chargé » (R3.2) | Un lien qui traverse un espace étroit entre deux tables reste illisible même si le côté est libre |
| 2026-08-19 | Visée de droite et évitement de couloir traités par une seule mécanique d'obstacles | Même problème sous deux formes ; évite deux seuils réglés séparément |
| 2026-08-19 | Croisements prohibés (R5), résolus par repositionnement utilisateur si inévitables | L'algorithme ne doit pas dégrader le tracé pour compenser un mauvais placement de tables |
| 2026-08-19 | R6 : orthogonalité + sortie perpendiculaire vers l'extérieur, waypoints incompatibles rejetés | Mieux vaut retomber sur l'auto-layout que rendre une chaîne oblique |
| 2026-08-19 | Une chaîne restaurée identique au tracé auto ne marque pas `_user_modified` | Une géométrie que personne n'a choisie ne doit pas figer la ligne |
| 2026-10-08 | R7 : auto-référence rendue en boucle latérale, jamais droite ni L | Une droite entre deux points de la même table passe derrière elle et devient invisible |
| 2026-12-06 | R8 : aucun lien à travers une table ; hiérarchie étendue au U | Un lien caché derrière une table fait lire une relation qui n'existe pas (`fact_Incident` : 3 liens sur 18) |
| 2026-12-06 | Le dégagement prime sur la répartition homogène (R8 > R4) | `fact → dim_Site` n'était fautif que parce que son ancrage tombait à pas régulier |
| 2026-12-06 | Glisser l'ancrage avant de changer de côté, changer de côté avant de changer de forme | Le plus petit écart au tracé de base ; les côtés ont été choisis pour une raison (R3.2) |
| 2026-12-06 | Ligne sans tracé dégagé dessinée en pointillés, pas de détour forcé | Signaler plutôt que masquer un placement de tables à revoir |
| 2026-12-06 | Les cadres de groupe ne sont pas des obstacles | Ce sont des repères visuels, un lien entre deux groupes doit les traverser |
| 2026-12-06 | R11 : ordre d'un faisceau d'après le tracé (coude), non le centre de la table d'en face | Deux croisements évitables sur trois L partant du même bord |
| 2026-12-06 | R12 : droite « esclave » et lignes modifiées réservent leur place sur le bord | Ancrages confondus mesurés sur 6 % des liens |
| 2026-12-06 | Glissement manuel au-delà du coin : l'accroche bascule sur le bord adjacent | Impossible sinon de faire passer un lien au-dessus de sa propre table |
| 2026-12-06 | Côtés d'une ligne modifiée déduits de ses waypoints à la restauration | Un U tracé à la main a des côtés qu'aucune règle auto ne choisirait ; ils étaient rejetés au rechargement |
| 2026-12-06 | Un seul routage par déplacement de table, budget de 25 ms pour R8 | 14 routages complets par mouvement de souris pour une table à 14 liens |
| 2026-12-06 | R13 : un tracé manuel dégradé par un déplacement repasse en auto ; repère visuel sur les liens manuels | `fact_Incident → dim_TimeSlot` resté accroché en bas de la table après le déplacement d'un groupe, sans que rien n'indique qu'il était figé |
| 2026-12-06 | Poignée placée sur la portion visible du segment, masquage différé | Une poignée sous une table était invisible, et disparaissait dès que la souris quittait le lien |
