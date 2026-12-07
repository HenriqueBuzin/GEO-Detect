"""Prepara origens trimestrais e avalia rankings no protocolo do artigo."""
from __future__ import annotations

import runpy
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.spatial import cKDTree
from sklearn.metrics import average_precision_score

RAIZ = Path(__file__).resolve().parents[1]
M = runpy.run_path(str(RAIZ / 'scripts/16_aprendizado_maquina.py'))
LADO_GRADE_M = 1250


def preparar_origem(dados, origem, lado):
    grade = M['GradeQuadrada'](lado)
    corte = M['corte'](origem)
    disp = M['disponiveis'](dados, origem)
    quadrados = M['universo_quadrados'](disp.cel_i.to_numpy(), disp.cel_j.to_numpy())
    indice = grade.celulas_por_quadrado(quadrados).index
    xy = (grade._ij(indice) + .5) * lado
    idade = (corte - disp.view_date).dt.days.to_numpy()
    recente = (disp.view_date >= corte - pd.DateOffset(months=24)).to_numpy()
    sazonal = (disp.view_date.dt.quarter == origem.quarter).to_numpy()
    area = np.log1p(disp.area_km2.to_numpy())
    eventos = disp[['cx', 'cy']].to_numpy()
    arvore = cKDTree(eventos)
    arvore_recente = cKDTree(eventos[recente])
    distancias = arvore_recente.query(xy, k=[1, 5])[0]
    frame = pd.DataFrame(index=indice)
    frame['distancia_recente'] = distancias[:, 0]
    frame['distancia_quinto'] = distancias[:, 1]
    frame['distancia_historico'] = arvore.query(xy)[0]
    for raio in (1000, 3000, 10000):
        frame[f'alertas_{raio}m'] = arvore_recente.query_ball_point(
            xy, raio, return_length=True
        )

    # Kernels gaussianos truncados a 4 desvios. Uma consulta cobre todos os raios.
    pares = cKDTree(xy).sparse_distance_matrix(arvore, 24000, output_type='coo_matrix')
    linha, evento = pares.row, pares.col
    distancia = pares.data
    for raio in (1500, 3000, 6000):
        base = np.exp(-.5 * (distancia / raio) ** 2) * (distancia <= 4 * raio)
        for meia_vida in (90, 180, 540):
            peso = base * np.exp2(-idade[evento] / meia_vida)
            frame[f'densidade_{raio}m_{meia_vida}d'] = np.bincount(
                linha, weights=peso, minlength=len(frame)
            )
        frame[f'sazonal_{raio}m'] = np.bincount(
            linha, weights=base * sazonal[evento], minlength=len(frame)
        )
        frame[f'area_{raio}m'] = np.bincount(
            linha, weights=base * area[evento] * np.exp2(-idade[evento] / 540),
            minlength=len(frame),
        )

    proprio = disp.groupby('celula').view_date
    frame['historico_total'] = proprio.size().reindex(indice, fill_value=0)
    frame['dias_ultimo_proprio'] = (corte - proprio.max().reindex(indice)).dt.days
    for meses in (3, 12, 24):
        janela = disp.view_date >= corte - pd.DateOffset(months=meses)
        frame[f'proprio_{meses}m'] = disp.loc[janela, 'celula'].value_counts().reindex(
            indice, fill_value=0
        )

    alvo = M['alvo'](dados, origem).copy()
    alvo['sem_registro'] = ~alvo.celula.isin(disp.celula)
    contagens = alvo.celula.value_counts().reindex(indice, fill_value=0).to_numpy()
    return frame.astype('float32'), alvo, contagens


def avaliar(frame, alvo, score, origem, modelo, lado):
    """Projeta o ranking na mesma grade fina e penaliza alvos fora da região pontuada."""
    assert len(score) == len(frame) and np.isfinite(score).all()
    grade_fina = M['GradeQuadrada'](LADO_GRADE_M)
    subcelulas = grade_fina.celulas_por_quadrado(frame.index, lado_ref_m=lado)
    repeticoes = (lado // grade_fina.lado_m) ** 2
    score_fino = np.repeat(score, repeticoes)
    celulas_alvo = pd.Index(alvo.celula_fina.unique())
    rotulo = subcelulas.index.isin(celulas_alvo)
    positivos_elegiveis = int(rotulo.sum())
    positivos_total = len(celulas_alvo)
    limite_recall = positivos_elegiveis / positivos_total
    ap = average_precision_score(rotulo, score_fino) * limite_recall
    prevalencia = rotulo.mean()
    return dict(
        origem=str(origem.date()), modelo=modelo, lado_m=lado,
        celulas_avaliadas=len(rotulo), celulas_positivas=positivos_total,
        celulas_positivas_avaliadas=positivos_elegiveis, alertas=len(alvo),
        area_elegivel_km2=len(rotulo) * (grade_fina.lado_m / 1000) ** 2,
        precisao_media=ap, referencia_sem_ranking=prevalencia * limite_recall,
    )
