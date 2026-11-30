# Scope: volume weak reminder (oscillation-box detector removed from scoring)

Status: volume-weak frequency and copy remain locked. Formal 1H scoring no longer
consumes an oscillation-box indicator; users may still read that overlay on the chart.
Does **not** change 1H formal trial titles (`EARLY_LONG_TRIAL` / `EARLY_SHORT_TRIAL`) or open TG by default.  
Resident unit: `systemd/amst-volume-weak-shadow.service` (log-only; TG env still default off).

## L locks

### 1) Oscillation-box detector — removed from the bot

The bot no longer reads an oscillation-box indicator for scoring, location, catalysts,
or hard gates. Formal location sources are IFVG, OTE, and POC.

### 2) Unclosed abnormal-volume weak reminder — **frequency + copy LOCKED**

| Rule | Detail |
|------|--------|
| Product | Weak reminder on **forming / unclosed** abnormal volume |
| Isolation | Must **not** mutate 1H cooldown, observation pending, formal scores, or formal title family |
| Bars | Forming-bar read OK for this weak path only; formal 1H stays closed-candle |
| Env master | `AMST_ABNORMAL_VOLUME_WEAK_ENABLED` default **`0`** |
| Copy | L-locked Chinese (see below); forbid 试多/试空 |
| Bias | Prefer miss over false positive |

## Isolation table

| Concern | Formal 1H trial | Volume weak |
|---------|-----------------|-------------|
| Candle | Closed 1H | **Forming** 15m / 1H volume OK |
| Score weight | Full evidence path | **No** formal score mutation |
| Sole-drive 试多/试空 | Via main-story + score gates | Never |
| Cooldown store | `SignalStateStore` / family | Own shadow dedupe only |
| TG | Existing formal path | Env default **off** |
| Titles | 试多/试空 | L-locked weak copy; forbid 试多/试空 |

## Volume weak — frequency (**L-locked** into code)

Wired in `engine/volume_weak.py` + `scripts/run_volume_weak_shadow.py` defaults.

| Knob | Locked value | Notes |
|------|--------------|-------|
| Hard abs volume | `MIN_15M_ABNORMAL_VOLUME` **or** `MIN_1H_ABNORMAL_VOLUME` (reuse `x_signals`) | Same hard floor as X lane |
| Min volume ratio | **1.8** vs `vol_sma20` (15m or 1H) | Stricter than X impulse 1.45 — prefer miss |
| Same-side cooldown | **4** × 15m bars | Per side |
| Opposite-side cooldown | **2** × 15m bars | Flip-flop dampen |
| Side from | Forming 15m body (`close` vs `open`) | Neutral/flat → no alert |
| Shadow log | `logs/volume_weak_shadow.log` | Via `amst-volume-weak-shadow` unit |
| TG | `AMST_ABNORMAL_VOLUME_WEAK_ENABLED=0` | Enable only after merge + shadow calm |

Env: `AMST_ABNORMAL_VOLUME_WEAK_ENABLED` (optional later chat id).

## Volume weak — copy (**L-locked**)

```
📍 BTC 未收盘放量弱提醒

15m 未收盘出现异常放量（偏多🟢 / 偏空🔴）。
vol≈{vol}  ratio≈{ratio}
这不是 1H 正式观察，只提醒看盘。
最终以 1H / 4H 为准。
```

- Side marker: `偏多🟢` or `偏空🔴` (not 试多/试空).
- `vol` integer; `ratio` one decimal.
- Implemented by `format_volume_weak_message`.

## Building blocks

| Piece | Role |
|-------|------|
| `engine/volume_weak.py` | Forming abnormal-volume evaluate + L-locked format |
| `engine/x_signals.py` / `abnormal.py` | Shared volume floors only |
| `scripts/run_volume_weak_shadow.py` | Log-only shadow (`--shadow`; never TG) |

## Phased delivery

1. Volume-weak code/shadow + L-locked frequency/copy + resident shadow unit; TG env default off.  
2. **Calibrate** — watch `volume_weak_shadow.log` before enabling TG.  
3. **Later** — TG enable after shadow healthy.

## Non-goals

- Mapping 1:1 to LuxAlgo Breakout/Deviation labels as high-weight drivers  
- Changing closed-1H formal policy / 试多/试空 templates  
- Enabling TG in the same cut without env default off  
- Mutating 1H cooldown or observation pending from volume weak  
- Merging / deploying / urging pull while user sleeps  

## Test plan

- Volume weak: forming bar can fire; `enabled=0` ⇒ `should_send_volume_weak_tg` false  
- Frequency constants locked (1.8 / 4 / 2) + floors from x_signals  
- Formatter matches L copy (偏多🟢/偏空🔴); forbids `试多` / `试空` / 草稿 / TODO  
- `./scripts/run_ci.sh` green  

## Rollback

```text
git checkout main && git reset --hard ceb42f1
# or revert the squash commit that lands this Draft
```

Host tip to restore before this Draft: **`ceb42f1`**.
