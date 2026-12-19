#!/usr/bin/env python3
"""Raspberry Pi の GPIO 入力(ボタン)で、サーバーのスピーカー再生の再生/一時停止を切り替える。

gpiozero を使う(任意。無くても app.py は動く。Pi 5 を含めて gpiozero 経由が無難)。
  sudo apt install python3-gpiozero    # venv の場合は --system-site-packages か pip install gpiozero lgpio

環境変数:
  GPIO_PLAY_PIN    ボタンを繋いだ GPIO の BCM 番号(例 17)。未設定なら何もしない
  GPIO_PULL        up(既定: 内蔵プルアップ。ボタンの片側を GND へ)/ down(内蔵プルダウン。ボタンの片側を 3.3V へ)
  GPIO_BOUNCE_MS   チャタリング除去(ミリ秒、既定 50)
"""
import os

_button = None  # gpiozero の Button はGCされると監視が止まるので保持する


def setup(on_press):
    """GPIO_PLAY_PIN が設定されていれば、押下時に on_press() を呼ぶよう登録する。登録できたら True。"""
    global _button
    raw = os.environ.get("GPIO_PLAY_PIN", "").strip()
    if not raw:
        return False
    try:
        pin = int(raw)
    except ValueError:
        print(f"gpio: GPIO_PLAY_PIN={raw!r} は BCM 番号(整数)で指定してください", flush=True)
        return False
    pull = os.environ.get("GPIO_PULL", "up").strip().lower()
    if pull not in ("up", "down"):
        print(f"gpio: GPIO_PULL={pull!r} は up か down にしてください", flush=True)
        return False
    try:
        bounce = max(0, int(os.environ.get("GPIO_BOUNCE_MS", "50"))) / 1000.0
    except ValueError:
        bounce = 0.05
    try:
        from gpiozero import Button
    except ImportError:
        print("gpio: gpiozero が見つかりません(sudo apt install python3-gpiozero)", flush=True)
        return False

    def _cb():
        try:
            on_press()
        except Exception as e:  # ボタン操作の失敗でサーバーを落とさない
            print("gpio: 操作に失敗:", e, flush=True)

    try:
        _button = Button(pin, pull_up=(pull == "up"), bounce_time=bounce or None)
    except Exception as e:
        print(f"gpio: GPIO{pin} を開けません: {e}", flush=True)
        return False
    _button.when_pressed = _cb
    print(f"gpio: GPIO{pin} (pull-{pull}) で再生/一時停止", flush=True)
    return True
