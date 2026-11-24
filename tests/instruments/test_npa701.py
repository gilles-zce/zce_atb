"""Analyseur NPA701 : premier contact et cohérence des lectures.

Le NPA est câblé entre la prise et la charge : relais ouvert, il ne voit
rien (NAN) ; relais fermé, il voit la tension de sortie de la prise et le
courant de la charge (210 Ω ≈ 1,1 A / 250 W à 230 V).
"""

from __future__ import annotations

import math

import pytest

from zce_atb.drivers.npa701 import FUNCTIONS, NpaError

pytestmark = pytest.mark.instruments


def test_identification_et_fonctions(npa):
    assert npa.idn().startswith("Rohde&Schwarz,NPA"), npa.idn()
    assert tuple(npa.query("CHANnel:MEASurement:FUNCtions?").split(",")) == FUNCTIONS
    assert npa.drain_errors() == []


def test_commande_invalide_detectee(npa):
    with pytest.raises(NpaError):
        npa.write("CHANnel:MEASurement:NOPE 1")
    assert npa.drain_errors() == []


def test_lecture_groupee_coherente(npa):
    """DATA? rend une valeur par fonction ; les gammes actives couvrent le
    banc (≥ 230 V, ≥ 1,1 A)."""
    m = npa.measure()
    v_range, i_range = npa.ranges()
    assert v_range >= 250.0 and i_range >= 1.5, (v_range, i_range)
    if m.has_signal:
        assert math.isnan(m.power_factor) or 0.0 <= m.power_factor <= 1.0, m
