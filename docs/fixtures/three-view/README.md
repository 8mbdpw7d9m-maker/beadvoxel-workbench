# 三视图合成 fixture

- `front.png` / `right.png` / `top.png`：同一体素角色的三向正交投影（1 格 = 1 个豆）；
- `truth.json`：真值体素集（`voxels=[x,y,z,p]`，`p` 为 palette 下标）；
- 方向：正面左→右 = -X→+X，上→下 = +Z→-Z；右视左→右 = 前脸→后脑；俯视上→下 = 后脑→前脸；
- 生成：`python3 scripts/make_threeview_fixture.py`（确定性，可重复生成）。
- 用途：步骤1 三视图交集建模回归测试；工作台三视图上传演示。
