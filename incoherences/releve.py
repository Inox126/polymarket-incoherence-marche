"""
Relevé en continu : cherche les écarts, les confirme et mesure leur durée.
Aucun ordre n'est passé.

    python -m incoherences.releve --minutes 5 --dry-run   # essai, n'enregistre rien
    python -m incoherences.releve --minutes 340           # relevé GitHub Actions
    python -m incoherences.releve --gamma --dry-run       # sans carnet (cotes Gamma)
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx

from . import carnets, catalogue, logique
from .client import make_client

DATA_DIR = Path(os.environ.get("INCOHERENCES_DATA_DIR",
                               Path(__file__).resolve().parent.parent / "data"))
CATALOGUE_S = 600           # relecture de la liste des marchés
GAIN_MIN = 0.10             # en dollars ; en dessous, sans intérêt


@dataclass
class Ecart:
    """Un écart suivi d'un passage à l'autre."""
    groupe: catalogue.Groupe
    debut: datetime
    vu: datetime
    premier: logique.Panier
    meilleur: logique.Panier
    passages: int = 1
    deja_la: bool = False       # présent dès le premier passage : durée minorée

    def ligne(self, encore_la: bool) -> dict:
        p = self.meilleur
        fins = [j.marche.echeance for j in p.jambes if j.marche.echeance]
        return {
            "debut": f"{self.debut:%Y-%m-%dT%H:%M:%SZ}", "fin": f"{self.vu:%Y-%m-%dT%H:%M:%SZ}",
            "duree_s": round((self.vu - self.debut).total_seconds()), "passages": self.passages,
            "tronque": int(self.deja_la or encore_la),
            "famille": self.groupe.famille, "groupe": self.groupe.cle,
            "gain": round(p.gain, 3), "gain_debut": round(self.premier.gain, 3),
            "mise": round(p.cout + p.frais, 2), "frais": round(p.frais, 3),
            "rendement": round(p.rendement, 5),
            "jours": round((max(fins) - self.debut).total_seconds() / 86400, 2) if fins else "",
            "jambes": json.dumps([{"cote": j.cote, "marche": j.marche.question, "id": j.marche.id,
                                   "evenement": j.marche.evenement, "quantite": round(j.quantite, 2),
                                   "prix": round(j.prix_moyen, 4)} for j in p.jambes],
                                 ensure_ascii=False),
        }


def ajouter(chemin: Path, lignes: list[dict]) -> None:
    if not lignes:
        return
    chemin.parent.mkdir(parents=True, exist_ok=True)
    neuf = not chemin.exists()
    with chemin.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(lignes[0]))
        if neuf:
            w.writeheader()
        w.writerows(lignes)


def sans_doublon(paniers: list[tuple[catalogue.Groupe, logique.Panier]]):
    """Un même achat peut ressortir dans plusieurs groupes : on ne le compte qu'une
    fois, en gardant d'abord les groupes les plus simples, puis les plus gros gains."""
    pris, out = set(), []
    for g, p in sorted(paniers, key=lambda gp: (bool(gp[0].y), -gp[1].gain, gp[0].cle)):
        jambes = {(j.marche.id, j.cote) for j in p.jambes}
        if not jambes & pris:
            pris |= jambes
            out.append((g, p))
    return out


class Detecteur:
    def __init__(self, client, gamma: bool = False):
        self.client, self.gamma = client, gamma
        self.groupes: list = []         # (groupe, matrice des paiements)
        self.marches: list = []
        self.lu = -float("inf")

    def catalogue(self) -> None:
        if time.monotonic() - self.lu < CATALOGUE_S and not self.gamma:
            return
        maintenant = datetime.now(timezone.utc)
        try:
            evs = catalogue.telecharger(self.client)
        except httpx.HTTPError as e:
            if not self.groupes:
                raise
            print(f"liste des marchés non relue : {e!r}", flush=True)
            return
        marches = [m for ev in evs for m in catalogue.lire_evenement(ev, maintenant)]
        self.groupes = [(g, logique.paiements(g)) for g in catalogue.grouper(marches)]
        self.marches = list({m.id: m for g, _ in self.groupes for m in g.marches}.values())
        self.lu = time.monotonic()

    def passage(self):
        """Une photo de tous les carnets -> (écarts confirmés, statistiques)."""
        self.catalogue()
        t0 = time.monotonic()
        offres = (carnets.offres_gamma(self.marches) if self.gamma
                  else carnets.offres_rapides(self.client, self.marches))
        t1 = time.monotonic()
        couts, seuls, brut, candidats = {}, {}, 0, []      # les groupes simples viennent d'abord
        for g, A in self.groupes:
            c = logique.cout_unitaire(g, A, offres)
            f = g.famille
            couts[f] = min(couts.get(f, 9.0), c)
            # les frais ne dépassent jamais 5 c par dollar : inutile de chercher plus loin
            if not g.y and c < 1.05 and logique.cout_unitaire(g, A, offres, False) < 1 - 1e-6:
                brut += 1
            if not g.y:
                seuls[g.x[0].grandeur] = c
            elif c > min(seuls.get(ms[0].grandeur, 9.0) for ms in (g.x, g.y)) - 1e-6:
                continue        # le lien entre les deux grandeurs n'apporte rien de plus
            if c < 1 - logique.MARGE:
                candidats.append((g, A))
        vus = []
        for g, A in candidats:
            p = logique.meilleur_panier(g, A, offres)
            if p and p.gain >= GAIN_MIN:
                vus.append((g, p, A))
        confirmes = []
        for g, p, A in vus:
            if not self.gamma:      # relecture de tous les carnets du groupe d'un seul coup
                p = logique.meilleur_panier(g, A, carnets.offres_exactes(self.client, g.marches))
            if p and p.gain >= GAIN_MIN:
                confirmes.append((g, p))
        confirmes = sans_doublon(confirmes)
        stats = {"ts": f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}",
                 "marches": len(self.marches), "groupes": len(self.groupes),
                 "avant_frais": brut, "apres_frais": len(candidats), "vus": len(vus),
                 "confirmes": len(confirmes), "gain": round(sum(p.gain for _, p in confirmes), 2),
                 "lecture_s": round(t1 - t0, 2), "total_s": round(time.monotonic() - t0, 2),
                 "couts": json.dumps({f: round(c, 4) for f, c in sorted(couts.items())},
                                     ensure_ascii=False)}
        return confirmes, stats


def boucle(det: Detecteur, minutes: float, pause: float, enregistrer: bool) -> None:
    fin, ouverts, premier, echecs = time.monotonic() + minutes * 60, {}, True, 0

    def clore(ecarts, encore_la=False):
        for e in ecarts:
            l = e.ligne(encore_la)
            print(f"  fin   {l['gain']:7.2f} $ sur {l['mise']:8.2f} $  {l['duree_s']:5d} s  {l['groupe']}",
                  flush=True)
            if enregistrer:
                ajouter(DATA_DIR / "ecarts" / f"{e.debut:%Y-%m}.csv", [l])

    try:
        while True:
            t0 = time.monotonic()
            try:
                confirmes, stats = det.passage()
                echecs = 0
            except httpx.HTTPError as e:    # panne passagère : on garde les écarts en cours
                echecs += 1
                print(f"passage manqué : {e!r}", flush=True)
                if echecs >= 10:
                    raise
                confirmes = None
            if confirmes is not None:
                maintenant = datetime.now(timezone.utc)
                ici = {g.cle: (g, p) for g, p in confirmes}
                clore([ouverts.pop(k) for k in list(ouverts) if k not in ici])
                for k, (g, p) in ici.items():
                    if k in ouverts:
                        e = ouverts[k]
                        e.vu, e.passages = maintenant, e.passages + 1
                        if p.gain > e.meilleur.gain:
                            e.meilleur = p
                    else:
                        ouverts[k] = Ecart(g, maintenant, maintenant, p, p, deja_la=premier)
                        print(f"  début {p.gain:7.2f} $ sur {p.cout + p.frais:8.2f} $  {k}", flush=True)
                        for j in p.jambes:
                            print(f"          {j.cote:3} {j.quantite:8.1f} à {j.prix_moyen:.4f}  "
                                  f"{j.marche.question}", flush=True)
                premier = False
                print(" ".join(f"{k}={v}" for k, v in stats.items() if k != "couts"), flush=True)
                if enregistrer:
                    ajouter(DATA_DIR / "releves" / f"{stats['ts'][:10]}.csv", [stats])
            attente = max(0.0, pause - (time.monotonic() - t0))
            if time.monotonic() + attente >= fin:
                break
            time.sleep(attente)
    finally:
        clore(list(ouverts.values()), encore_la=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=0, help="0 = un seul passage")
    ap.add_argument("--pause", type=float, default=30, help="secondes entre deux passages")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--gamma", action="store_true", help="cotes Gamma, sans carnet ni quantité")
    args = ap.parse_args()
    with make_client() as client:
        boucle(Detecteur(client, args.gamma), args.minutes, args.pause,
               enregistrer=not (args.dry_run or args.gamma))


if __name__ == "__main__":
    main()
