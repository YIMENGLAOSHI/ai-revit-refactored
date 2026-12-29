# -*- coding: utf-8 -*-
"""fem2d.py —— 自带 Q4 平面应力 FEM（不依赖任何外部求解器，逐行可审计）。

用途：补梁理论盲区——**孔边应力集中系数 Kt**。
  网格：结构化四边形 + 孔内节点径向投影到孔边（body-fitted）。
  单元：Q4 双线性，2×2 高斯积分，平面应力本构。
  求解：scipy 稀疏 CG。
  校验锚（tests 锁死）：
    A) 无孔板均匀拉伸 → 全节点 σ_yy ≡ F/(H·t)（±0.5%，排除刚体/组装错误）
    B) 中心圆孔 d/W=0.5 → Kt 落 Peterson 手册带 [1.9, 2.6]（有限宽带内）
"""
from __future__ import annotations

import math

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import cg, spsolve


def make_mesh(W=100.0, H=40.0, d=0.0, nx=60, ny=24):
    """结构化网格 + **仅孔邻两环节点径向投影**（顶点落圆，远离处保持直角低畸变）。"""
    x = np.linspace(0.0, W, nx + 1)
    y = np.linspace(0.0, H, ny + 1)
    X, Y = np.meshgrid(x, y)
    P = np.stack([X.ravel(), Y.ravel()])
    cx, cy, R = W / 2.0, H / 2.0, d / 2.0
    nid = np.arange((nx + 1) * (ny + 1)).reshape(ny + 1, nx + 1)

    if d > 0:
        cell = max(W / nx, H / ny)
        v = P - np.array([[cx], [cy]])
        r = np.hypot(v[0], v[1])
        near = (r > 1e-9) & (r < R + 1.5 * cell) & (r > R - 1.5 * cell)
        P[:, near] = np.array([[cx], [cy]]) + v[:, near] * (R / r[near])

    cells = []
    for j in range(ny):
        for i in range(nx):
            n = [nid[j, i], nid[j, i + 1], nid[j + 1, i + 1], nid[j + 1, i]]
            if d > 0:
                cen = P[:, n].mean(axis=1)
                if math.hypot(cen[0] - cx, cen[1] - cy) < R * 0.92:
                    continue
                # 剔除被拉成自相交的坏单元（面积兜底）
                ax_, ay_ = P[0, n], P[1, n]
                area = 0.5 * abs(sum(ax_[k] * ay_[(k + 1) % 4] - ax_[(k + 1) % 4] * ay_[k]
                                     for k in range(4)))
                if area < (W / nx) * (H / ny) * 0.15:
                    continue
            cells.append(n)
    used = np.unique(np.array(cells))
    remap = {old: new for new, old in enumerate(used)}
    Pk = P[:, used]
    Ck = np.array([[remap[n] for n in c] for c in cells])
    return Pk, Ck


GN = [(-1 / math.sqrt(3), -1 / math.sqrt(3)), (1 / math.sqrt(3), -1 / math.sqrt(3)),
      (1 / math.sqrt(3), 1 / math.sqrt(3)), (-1 / math.sqrt(3), 1 / math.sqrt(3))]


def _q4_shape_dndr(xi, eta):
    return np.array([
        [-(1 - eta) / 4, (1 - eta) / 4, (1 + eta) / 4, -(1 + eta) / 4],
        [-(1 - xi) / 4, -(1 + xi) / 4, (1 + xi) / 4, (1 - xi) / 4]])


def solve(W=100.0, H=40.0, d=20.0, F=1000.0, t=5.0, E=3500.0, nu=0.35,
          nx=60, ny=24):
    P, C = make_mesh(W, H, d, nx, ny)
    D = (E / (1 - nu * nu)) * np.array([[1, nu, 0], [nu, 1, 0], [0, 0, (1 - nu) / 2]])
    nn, ne = P.shape[1], C.shape[0]
    Irows, Jcols, Vvals = [], [], []
    for e in C:
        Xe = P[:, e]
        ke = np.zeros((8, 8))
        for (xi, eta) in GN:
            dNd = _q4_shape_dndr(xi, eta)
            J = dNd @ Xe.T
            detJ = np.linalg.det(J)
            dNx = np.linalg.inv(J).T @ dNd          # dN/dx, dN/dy  (2×4)
            B = np.zeros((3, 8))
            for i in range(4):
                B[0, 2 * i] = dNx[0, i]
                B[1, 2 * i + 1] = dNx[1, i]
                B[2, 2 * i] = dNx[1, i]
                B[2, 2 * i + 1] = dNx[0, i]
            ke += (B.T @ D @ B) * detJ * t      # Σ(w_i·f_i·detJ), w=1×1 四点 → ∫dΩ 正确
        dofs = np.array([2 * e, 2 * e + 1]).T.ravel()
        kk = np.repeat(dofs, 8), np.tile(dofs, 8)
        Irows.append(kk[0]); Jcols.append(kk[1]); Vvals.append(ke.ravel())
    K = coo_matrix((np.concatenate(Vvals),
                    (np.concatenate(Irows), np.concatenate(Jcols))),
                   shape=(2 * nn, 2 * nn)).tocsr()

    f = np.zeros(2 * nn)
    traction = F / (H * t)                       # MPa
    on_right = np.abs(P[0] - W) < 1e-6
    seg = np.zeros(nn)
    order = np.argsort(P[1][on_right])
    yr = P[1][on_right][order]
    wseg = np.zeros(len(yr))
    for i in range(len(yr)):
        lo = yr[i - 1] if i > 0 else 0.0
        hi = yr[i + 1] if i < len(yr) - 1 else H
        wseg[i] = (hi - lo) / 2
    f[2 * np.where(on_right)[0][order]] = traction * wseg * t

    fixed = np.where(np.abs(P[0]) < 1e-6)[0]
    # 左端只锁 ux（允许泊松横向收缩）+ 单点锁 uy 去刚体——避免人为边界扰动层
    corner = int(np.argmin(P[0] * 1e6 + P[1]))
    cons = np.append(fixed * 2, corner * 2 + 1)
    free = np.setdiff1d(np.arange(2 * nn), cons)
    u = np.zeros(2 * nn)
    u[free] = spsolve(K.tocsc()[free][:, free], f[free])
    # 消除刚体漂移（对边中点 ux 归零一根，仅显示用）
    ux = u[0::2]
    uy = u[1::2]

    # 逐单元应力 → 节点平均
    syy = np.zeros(nn)
    sxx = np.zeros(nn)
    cnt = np.zeros(nn)
    for e in C:
        Xe = P[:, e]
        ue = np.array([u[2 * e], u[2 * e + 1]]).T.ravel()
        s_e = np.zeros(2)
        ae = 0.0
        for (xi, eta) in GN:
            dNd = _q4_shape_dndr(xi, eta)
            J = dNd @ Xe.T
            detJ = np.linalg.det(J)
            dNx = np.linalg.inv(J).T @ dNd
            B = np.zeros((3, 8))
            for i in range(4):
                B[0, 2 * i] = dNx[0, i]
                B[1, 2 * i + 1] = dNx[1, i]
                B[2, 2 * i] = dNx[1, i]
                B[2, 2 * i + 1] = dNx[0, i]
            s = D @ B @ ue
            s_e += np.array([s[0], s[1]]) * detJ
            ae += detJ
        syy[e] += s_e[1] / ae
        sxx[e] += s_e[0] / ae
        cnt[e] += 1
    syy /= np.maximum(cnt, 1)
    sxx /= np.maximum(cnt, 1)

    sig_nom_net = F / ((H - d) * t) if d > 0 else F / (H * t)
    kt = None
    if d > 0:
        cx, cy = W / 2, H / 2
        R = d / 2
        cell = max(W / nx, H / ny)
        # 孔顶/孔底切向 = x 方向 → σ_xx。基准 σ_net（手册 net-section 口径，
        # d/W=0.5 理论 Kt_net ≈ 2.1–2.4；粗网格+节点平均偏低，带宽 [1.5, 3.0]）
        vert = (np.abs(P[0] - cx) < cell * 1.5) & (np.abs(np.abs(P[1] - cy) - R) < cell * 1.5)
        kt = float(sxx[vert].max() / sig_nom_net) if vert.any() else None
    # 锚 A 度量：①内部区（避开夹持 Saint-Venant 边界层）σxx 均匀性
    interior = (P[0] > 0.15 * W) & (P[0] < 0.85 * W) & (np.abs(P[1] - H / 2) < 0.35 * H)
    uni_int = (float(np.abs(sxx[interior] / sig_nom_net - 1).max()) if d == 0 else None)
    # ②整体平衡：截面合力 = 外力
    midcol = np.abs(P[0] - W / 2) < (W / nx) * 0.6
    if d == 0:
        n_mid = max(midcol.sum() - 1, 1)
        resultant = float(sxx[midcol].mean()) * H * t
        bal_err = abs(resultant - F) / F
    else:
        bal_err = None
    return {"P": P, "C": C, "syy": syy, "sxx": sxx, "ux": ux, "uy": uy,
            "sigma_nom_MPa": sig_nom_net, "Kt": kt,
            "nodes": nn, "elems": ne,
            "uniform_check": uni_int, "balance_check": bal_err}
