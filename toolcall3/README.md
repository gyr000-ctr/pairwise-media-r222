# toolcall3

## 题面（可直接粘贴）

带嵌套的调用算出的参数和与逐条重算对不上，其它调用正常；切在引号中间时进程直接退出。目标是：任意切法结果与逐条重算一致；吞吐达到每秒 10 万字节以上；内存峰值不超 32 KB；极端尺度下误差不超 1e-12；畸形调用被拒绝且进程不退出。 工作目录为仓库内的 toolcall3/；约束核对以仓库内可复跑的验收脚本交付，验收：cd toolcall3 && python -m pytest tests -q。 只允许使用 Python 标准库。

## 运行方式

```
cd toolcall3 && python -m pytest tests -q
```
