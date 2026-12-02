# 共享光纤离线教具（Shared Fiber Offline Teaching Aid）

一条**完全离线**、无真实设备、仅依赖 Python3 标准库的共享光路调度教具。
档案室在约定短窗收取两份带校验的目录页，访客站租用剩余时段；系统必须在
**回波有歧义、单端测不到各段损耗**的前提下，只凭真正收到过的区间观测，
推出仍可能的端到端损耗组合，并据此离线调度、核验内容/回执/逾窗。

## 一、题目约束 → 教具落点对照

| 题目要素 | 教具实现 | 关键文件 |
| --- | --- | --- |
| 分支、不同长度接头、同距离格回波 | 虚构 PON 拓扑，OTDR 0.5km 距离盒，接头 j1–j4 损耗为未知量 | `src/plant.py` |
| 单端向量不到每段损失 | 回波只以两两求和出现（x2+x4、x2+x3），独立约束秩 2 < 未知量 3 | `src/plant.py: otamar_bins` |
| 两端巡测回波区间、分支切换记录、校正参考件 | 区间型观测 + 切换日志 + 参考件一致性/跨端相交核验 | `tools/make_observations.py`、`src/patrol_analysis.py` |
| 据真实观测推哪些端到端损耗组合仍可能 | 分数坐标凸多面体，自研两阶段单纯形求范围、枚举顶点 | `src/fractional_lp.py`、`src/polytope.py` |
| 同一接头误差约束多条光路，交接入台核用 | 共享变量半平面导出，接入台独立重建并核对范围 | `outputs/handoff_constraints.json`、`src/verify.py: handoff_cross_check` |
| 有限发射档（不可无限增大功率） | 固定 5 档 `[-6,-2,2,6,10] dBm`，无档可配即拒绝 | `src/plant.py: TX_LEVELS_DBM` |
| 连续发送后的接收恢复时间 | 半双工模型，发送后需 `recovery_slots` 空闲格才能接收 | `src/scheduler.py` |
| 买下的访客基础窗口 | 时隙 9–18，边缘时隙 10/11 有条件借出 | `src/scheduler.py` |
| 全空闲/全拒/无限功率都不能交差 | 自适应方案在容量、拒绝、有限档之间取平衡，压力请求显式拒绝 | `src/scheduler.py`、`tests/test_end_to_end.py` |
| 两方案，选一路 | 实现 conservative 与 adaptive，**选定 adaptive 并签发** | 下文“方案选择” |
| 按真实允许损耗与前一帧强度发送 | 数据帧按可行域最差档，回执按前一帧实测 RSSI 闭环降档 | `src/driver.py` |
| 缓冲区重建目录页/样件、回执、逾窗核实 | CRC32 分片重组 + SHA256 清单核对 + 截止期审计 | `src/framing.py`、`src/driver.py` |
| 反事实一：换一笔回波所属分支 | 叠合回波改挂 solo，边缘时隙收回，承诺件仍按时 | `src/training.py: reassign_echo_branch` |
| 反事实二：仅换慢恢复接收器 | r=2 顶掉 ACK 窗强制留空并登记逾窗，目录页仍按时 | `inputs/stage2_receivers_slow.json` |

## 二、两阶段与门禁

教具严格分两阶段，体现“**签发维护依据后，接入台才收到接收器与收件单**”：

1. **维护阶段（只吃区间，不碰真值）**
   `patrol_analysis.py` 仅读取 `inputs/*observations/switch/reference/topology`，
   把每条区间翻成多面体半平面，输出维护依据。
2. **接入台阶段（门禁）**
   `verify.py` 启动即检查 `outputs/maintenance_basis.json` 是否存在，
   缺失则 `SystemExit("门禁失败…")`（见 `tests/test_end_to_end.py: test_gate_blocks_without_basis`）。

真值隔离：`inputs/ground_truth.json` 只被观测生成器与物理层 `PhysicalPlant` 读取，
分析/调度/驱动只能消费区间与实测 RSSI。

## 三、方案选择（题目要求“选一路”）

- **conservative（保守离线档）**：按巡测最差损耗预留固定功率档与守卫间隔，
  全程离线可执行，但边缘时隙不借出，访客容量 = 1 个发送时隙，访客档 `-2 dBm`。
- **adaptive（自适应，本教具选定签发）**：先保档案室保底时隙（绝不被借出），
  在接收窗发一个短训练脉冲（时隙 8）收窄整体损耗范围，再在“回波归属签名一致 +
  档位覆盖收窄后最差损耗”两条件下借出边缘时隙 10/11。访客容量升到 3，
  访客档降到 `-6 dBm`；回波仍有歧义（签名不符）时强制收回边缘、保住先前承诺。

选定理由：在不牺牲档案室两份目录页保底、不突破有限发射档与恢复时间的前提下，
自适应方案相对保守方案多容纳 2 个访客发送时隙并降低发射功率，且保留了
“歧义未消即收回”的安全回退。两方案结果都在 `outputs/verification_report.json` 可对照。

## 三·补、补课券清算窗口（共享光路课室新增）

三家分馆课室检修停开，教师按正有理数刻捐出授课时间。新增一套**独立清算内账**，
全程 `fractions.Fraction` 精确分数、纯标准库，复用既有 `fractional_lp` 单纯形
与 `framing` 的分片/校验思路，不改动原光路调度任何模块。

- **登记席（`voucher_model.py` / `voucher_registry.py`）**：多站碎片按
  （季别, 券号）归并重建券面，同一张多站重复收妥只登一次；字段冲突或缺片即挂起。
  重建券逐条核对发券人封存的当季目录；改额度/班别须有目录内**可验替代关系 +
  完整新券**，旧券随即作废；目录已指定替换件却仍在半途 → 整季先挂账等补件。
  验过的空目录可清零，缺/未验目录不据此结清。
- **清算席（`clearing.py`）**：独立收各班盖章停课数（同章号重复只占一次），
  同季按班别拆券，分出不超票面、班实得不超停课数。公平序为先把最小实得顶到
  最高、再逐位上提（leximin），允许精确分数；仍有同分再按登记班号取字典序最大。
- **两种核法互相验算**：
  - 流网注水 `rational_flow.WaterFill`：券→班二分容量网，带容量下界的 Dinic
    可行流逐层定公平水位，临界水位由子集最大容量最大流精确给出，并读出卡住班组；
  - 分层有理 LP `rational_lp.LeximinLP`：每笔券-班分配一个有理变量，辅助变量
    `t` 做 max-min 分层固定，再按班号次序定型逐券逐班划拨。
  两核班实得向量必须严格一致，划拨再过一遍硬约束核验，否则报错拒出。
- **卡住说明与内账**：每个未补足班给出“可用券合计 / 已占 / 残余”或标注已补足；
  券保留未用余额；办结回执带确定性回执号，同一份再送来只认一次、不二次占用
  （`outputs/makeup_ledger.json`）。200 个随机有理实例做双核法交叉与 leximin
  最优性探测（`tests/test_makeup_clearing.py`）。
- 题面算例落点：基准 4 刻(仅东)+2 刻(三班) → 东4/西1/北1；第一张券完整验为
  东、西两班 → 三班各 2；北班仅停半刻 → 东4/西3/2/北1/2；另开一季演示同号券
  双站去重、替代件缺片挂账、补件后结算（含 1/3、2/3 分数停课章）。

## 四、目录结构

```
inputs/                         离线输入（观测、拓扑、接收器、收件单、隐藏真值）
src/
  fractional_lp.py              分数两阶段单纯形（Bland 防循环）
  polytope.py                   区间约束多面体：范围/顶点/二维凸包/约束导出
  plant.py                      虚构光路、距离格、发射档、接收器
  patrol_analysis.py            维护分析 → 维护依据（阶段一）
  training.py                   训练脉冲收束 + 回波改挂反事实
  framing.py                    CRC32 分帧、重组缓冲、SHA256 清单
  scheduler.py                  半双工时隙调度（两方案）
  driver.py                     物理层仿真 + 双独立驱动 + 闭环 ACK 档
  verify.py                     接入台总编排与核验（阶段二）
  voucher_model.py              补课券/碎片/封存目录/停课章领域模型与分数序列化
  voucher_registry.py           登记席：碎片重建、目录核对、替代作废、挂账补件
  rational_flow.py              核法一：有理容量下界流 + 逐层公平注水（leximin）
  rational_lp.py                核法二：有理变量分层 LP（复用分数单纯形）
  clearing.py                   清算席：双核法交叉验算、卡住说明、内账与回执幂等
  makeup_clearing.py            补课券清算窗口主驱动（四季算例落盘）
tools/make_observations.py      由虚构真值生成区间观测
tests/                          数值核心自测 + 端到端回归（含门禁测试）
outputs/                        维护依据、凸包、移交约束、载荷、核验报告、清算内账
run_all.sh                      一键离线复跑
```

## 五、运行

```bash
./run_all.sh
# 或分步
python3 tools/make_observations.py
python3 src/patrol_analysis.py
python3 src/verify.py
python3 src/access_desk_check.py
python3 src/makeup_clearing.py
python3 tests/test_lp_core.py
python3 tests/test_end_to_end.py
python3 tests/test_makeup_clearing.py
```

## 六、关键结论（一次复跑的代表性输出）

- 接头歧义域非退化，例如 `x2 ∈ [0, 0.85] dB`、`x3 ∈ [0, 1.10] dB`；
  端到端 `(P1,P2)` 是 6 顶点凸包而非单点。
- 自适应 vs 保守：访客容量 3 vs 1，访客档 `-6` vs `-2 dBm`，目录页均按时、清单全通过。
- 回波改挂：边缘时隙 10/11 被收回，容量回落到 1，档案室承诺不受影响。
- 慢恢复接收器：访客 ACK 窗（时隙 15）强制留空并登记逾窗，两份目录页与访客数据帧仍按时送达。
- 压力请求：无满足恢复时间与截止期的空闲时隙，被显式拒绝（而非全拒或抬高功率）。

所有数值经 `tests/test_lp_core.py` 的 2000 个随机可行 LP（可行性、目标值与解严格
一致、随机可行点最优性）与顶点/范围交叉一致性校验。
