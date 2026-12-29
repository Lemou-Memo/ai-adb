package dev.local.aiadb.fixture._lane_;

import android.app.Activity;
import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Typeface;
import android.os.Bundle;
import android.util.Log;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewConfiguration;
import android.view.WindowInsets;
import android.view.WindowInsetsController;

/** Offline visual test target. Both launchers share the source, never app data. */
public final class ProbeActivity extends Activity {
    private ProbeView probe;
    private int taps, swipes, x, y;
    private String action = "READY";
    private String lane;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        lane = getPackageName().endsWith(".a") ? "A" : "B";
        if (saved != null) {
            taps = saved.getInt("taps");
            swipes = saved.getInt("swipes");
            x = saved.getInt("x");
            y = saved.getInt("y");
            action = saved.getString("action", "READY");
        }
        getWindow().setDecorFitsSystemWindows(false);
        probe = new ProbeView(this);
        setContentView(probe);
    }

    @Override protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        out.putInt("taps", taps);
        out.putInt("swipes", swipes);
        out.putInt("x", x);
        out.putInt("y", y);
        out.putString("action", action);
    }

    @Override public void onWindowFocusChanged(boolean focus) {
        super.onWindowFocusChanged(focus);
        WindowInsetsController bars = getWindow().getInsetsController();
        if (focus && bars != null) {
            bars.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
            bars.hide(WindowInsets.Type.systemBars());
        }
    }

    private final class ProbeView extends View {
        private final Paint p = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final int slop = ViewConfiguration.get(getContext()).getScaledTouchSlop();
        private final int paper = lane.equals("A") ? 0xffb8f5e1 : 0xff4525a5;
        private final int ink = lane.equals("A") ? 0xff073f35 : 0xfff5eeff;
        private final int chip = lane.equals("A") ? 0xfffaffab : 0xffffbb84;
        private final Typeface heavy = Typeface.create("sans-serif-black", Typeface.NORMAL);
        private final Typeface medium = Typeface.create("sans-serif-medium", Typeface.NORMAL);
        private float startX, startY;
        private boolean dragging, active;

        ProbeView(Context context) {
            super(context);
            setClickable(true);
        }

        @Override public boolean onTouchEvent(MotionEvent e) {
            switch (e.getActionMasked()) {
                case MotionEvent.ACTION_DOWN:
                    startX = e.getRawX();
                    startY = e.getRawY();
                    dragging = false;
                    active = true;
                    break;
                case MotionEvent.ACTION_MOVE:
                case MotionEvent.ACTION_UP:
                    if (!active) break;
                    dragging |= Math.hypot(e.getRawX() - startX, e.getRawY() - startY) > slop;
                    if (e.getActionMasked() == MotionEvent.ACTION_UP) {
                        active = false;
                        x = Math.round(e.getRawX());
                        y = Math.round(e.getRawY());
                        if (dragging) {
                            swipes++;
                            action = "SWIPE";
                        } else {
                            taps++;
                            action = "TAP";
                            performClick();
                        }
                        String event = "lane=" + lane + " display=" + getDisplay().getDisplayId()
                            + " action=" + action + " taps=" + taps + " swipes=" + swipes
                            + " x=" + x + " y=" + y;
                        Log.i("AiAdbFixture", event);
                        setContentDescription(event);
                        invalidate();
                    }
                    break;
                case MotionEvent.ACTION_POINTER_DOWN:
                case MotionEvent.ACTION_CANCEL:
                    active = false;
                    break;
            }
            return true;
        }

        @Override public boolean performClick() {
            super.performClick();
            return true;
        }

        private void label(Canvas c, String s, float left, float baseline, float size,
                           float width, Typeface type, int color) {
            p.setTypeface(type);
            p.setTextSize(size);
            p.setTextSize(size * Math.min(1f, width / p.measureText(s)));
            p.setColor(color);
            c.drawText(s, left, baseline, p);
        }

        @Override protected void onDraw(Canvas c) {
            super.onDraw(c);
            c.drawColor(paper);
            float scale = Math.min(getWidth() / 1024f, getHeight() / 640f);
            c.translate((getWidth() - scale * 1024) / 2, (getHeight() - scale * 640) / 2);
            c.scale(scale, scale);
            label(c, "AI-ADB     /     INPUT TEST", 60, 74, 22, 520, medium, ink);
            label(c, "DISPLAY   " + getDisplay().getDisplayId(), 788, 74, 22, 176, medium, ink);
            p.setAlpha(100);
            c.drawRect(60, 105, 964, 107, p);
            c.drawRect(60, 529, 964, 531, p);
            c.drawRect(493, 316, 964, 318, p);
            label(c, lane, 52, 462, 405, 376, heavy, ink);
            label(c, "TAPS", 493, 178, 22, 191, medium, ink);
            label(c, "SWIPES", 735, 178, 22, 211, medium, ink);
            label(c, "" + taps, 488, 278, 100, 208, heavy, ink);
            label(c, "" + swipes, 730, 278, 100, 224, heavy, ink);
            label(c, "LAST UP     /     X, Y  (PX)", 493, 382, 22, 470, medium, ink);
            label(c, taps + swipes == 0 ? "—" : x + ", " + y, 490, 465, 68, 474, medium, ink);
            p.setColor(chip);
            c.drawRoundRect(60, 557, 202, 607, 25, 25, p);
            label(c, action, 94, 590, 23, 94, heavy, 0xff202020);
            label(c, getWidth() + " × " + getHeight() + " PX", 788, 590, 22, 176, medium, ink);
        }
    }
}
