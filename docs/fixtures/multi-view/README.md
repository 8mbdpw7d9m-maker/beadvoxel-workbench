# 任意传图（6 视图）fixture

- `front/back/left/right/top/bottom.png`：同一体素角色的六个正交投影（1 格 = 1 豆）；
- `truth.json`：真值体素集；
- 方向：front 上=头顶/左=画面左；back 为背面镜像（左=画面右）；left 上=头顶/左=后脑；right 上=头顶/左=前脸；top 上=后脑/左=画面左；bottom 上=前脸/左=画面左；
- 生成：`python3 scripts/make_multiview_fixture.py`（确定性）。
