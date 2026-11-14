# tools/connectors — DSH 拼豆工作台的软件连接器（纯标准库）
#
# 由 DSH 插件工作台的主服务 import：
#     sys.path.insert(0, "<project-root>/tools")
#     from connectors import vengi, blender
# 所有连接器只用 Python 标准库（subprocess + json + struct），不依赖 Pillow/numpy。
