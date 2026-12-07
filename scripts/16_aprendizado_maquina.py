"""Atributos históricos e parâmetros da Random Forest adaptada."""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault('OMP_NUM_THREADS', '2')

import numpy as np
import pandas as pd
import sklearn
from scipy.spatial import cKDTree
from sklearn.ensemble import RandomForestClassifier
from threadpoolctl import threadpool_limits

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))
from geodetect.avaliacao import HORIZONTE, alvo, corte, disponiveis, origens_dev, universo_quadrados
from geodetect.dados import DEV, carregar_preparado
from geodetect.grades import GradeQuadrada
from geodetect.modelos import k_orcamento, media_vizinhos, prob_selecao

ATRIBUTOS = [
    'distancia_recente', 'distancia_quinto', 'distancia_historico',
    'alertas_1km', 'alertas_3km', 'alertas_10km',
    'vizinhos_3m', 'vizinhos_12m', 'vizinhos_24m', 'fracao_vizinhos_ativos',
    'historico_total', 'dias_ultimo_proprio',
]
PARAMETROS_RF = dict(
    n_estimators=100, max_depth=8, min_samples_leaf=30, max_features='sqrt',
    class_weight='balanced_subsample', random_state=2027, n_jobs=2,
)


def atributos_historicos(dados: pd.DataFrame, origem: pd.Timestamp) -> pd.DataFrame:
    """Os atributos e a população elegível usam apenas informações anteriores ao corte."""
    grade = GradeQuadrada(2500)
    disp = disponiveis(dados, origem)
    recente = disp[disp.view_date >= corte(origem) - pd.DateOffset(months=24)]
    universo = universo_quadrados(disp.cel_i.to_numpy(), disp.cel_j.to_numpy())
    celulas = grade.celulas_por_quadrado(universo).index.to_numpy()
    centros = grade.poligonos(celulas).centroid
    xy = np.column_stack((centros.x, centros.y))
    arvore = cKDTree(recente[['cx', 'cy']])
    distancia = arvore.query(xy, k=min(5, len(recente)))[0]
    if distancia.ndim == 1:
        distancia = distancia[:, None]
    frame = pd.DataFrame(index=pd.Index(celulas, name='celula'))
    frame['distancia_recente'] = distancia[:, 0]
    frame['distancia_quinto'] = distancia[:, -1]
    frame['distancia_historico'] = cKDTree(disp[['cx', 'cy']]).query(xy)[0]
    for raio in (1, 3, 10):
        frame[f'alertas_{raio}km'] = arvore.query_ball_point(xy, raio * 1000, return_length=True)
    vizinhos = grade.vizinhos(celulas)
    viz = np.array([vizinhos[c] for c in celulas], dtype=object)
    for meses in (3, 12, 24):
        eventos = disp[disp.view_date >= corte(origem) - pd.DateOffset(months=meses)]
        contagem = eventos.groupby('celula').size()
        frame[f'vizinhos_{meses}m'] = media_vizinhos(contagem, viz)
    frame['fracao_vizinhos_ativos'] = media_vizinhos(contagem.gt(0).astype(float), viz)
    frame['historico_total'] = disp.groupby('celula').size().reindex(celulas, fill_value=0)
    ultima = disp.groupby('celula').view_date.max().reindex(celulas)
    frame['dias_ultimo_proprio'] = (corte(origem) - ultima).dt.days
    frame['proprio_recente'] = frame.index.isin(recente.celula.unique())
    frame['sem_registro'] = frame.historico_total == 0
    return frame


def avaliar(frame, tgt, score, regra, modelo, origem):
    k = k_orcamento(.05, 6.25 * len(frame), 6.25)
    proprio = frame.proprio_recente.to_numpy()
    novas = frame.sem_registro.to_numpy()
    antigas = ~novas & ~proprio
    vagas = k - proprio.sum()
    assert 0 < vagas <= min(novas.sum(), antigas.sum())
    p = proprio.astype(float)
    if regra == 'sem_reserva':
        p[~proprio] = prob_selecao(score[~proprio], vagas)
    else:
        fracao = regra / 100
        vagas_novas = int(round(fracao * vagas))
        p[novas] = prob_selecao(score[novas], vagas_novas)
        p[antigas] = prob_selecao(score[antigas], vagas - vagas_novas)
    assert np.isclose(p.sum(), k)
    capturas = pd.Series(p, index=frame.index).reindex(tgt.celula, fill_value=0).to_numpy()
    # A classificação dos alvos inclui os que ficaram fora do universo elegível.
    grupo_novo = tgt.sem_registro.to_numpy()
    return {
        'origem': str(origem.date()), 'modelo': modelo, 'regra': str(regra),
        'k': k, 'vagas_sem_registro': p[novas].sum(),
        'alvos': len(tgt), 'alvos_sem_registro': grupo_novo.sum(),
        'alvos_com_registro': (~grupo_novo).sum(),
        'capturados_sem_registro': capturas[grupo_novo].sum(),
        'capturados_com_registro': capturas[~grupo_novo].sum(),
    }
