import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.PixelFormat;
import android.hardware.display.DisplayManager;
import android.hardware.display.VirtualDisplay;
import android.media.Image;
import android.media.ImageReader;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.Looper;
import java.io.*;
import java.nio.ByteBuffer;

/** A single shell-owned, non-mirroring virtual display. stdin EOF releases it. */
public final class AiScreen {
    private static final OutputStream OUT = new BufferedOutputStream(new FileOutputStream(FileDescriptor.out));
    private static final Object LOCK = new Object();
    private static Image latest;
    private static void packet(String kind, byte[] data) throws IOException {
        // Some Windows adb shell clients expand LF to CRLF even with -T.
        data = android.util.Base64.encode(data, android.util.Base64.NO_WRAP);
        OUT.write(("AIADB " + kind + " " + data.length + "\n").getBytes("UTF-8"));
        OUT.write(data);
        OUT.flush();
    }
    private static Context shellContext() throws Exception {
        Looper.prepareMainLooper();
        Class<?> at = Class.forName("android.app.ActivityThread");
        Object thread = at.getMethod("systemMain").invoke(null);
        Context system = (Context) at.getMethod("getSystemContext").invoke(thread);
        return system.createPackageContext("com.android.shell", 0);
    }
    private static byte[] frame(boolean png) throws Exception {
        Bitmap bmp;
        synchronized (LOCK) {
            if (latest == null) LOCK.wait(1500);
            if (latest == null) return new byte[0];
            Image.Plane plane = latest.getPlanes()[0];
            if (plane.getPixelStride() != 4) throw new IOException("unexpected pixel stride");
            int w = latest.getWidth(), h = latest.getHeight(), stride = plane.getRowStride();
            ByteBuffer src = plane.getBuffer().duplicate();
            src.rewind();
            if (stride != w * 4) {
                ByteBuffer dst = ByteBuffer.allocateDirect(w * h * 4);
                for (int y=0; y<h; y++) {
                    src.limit(y*stride + w*4).position(y*stride);
                    dst.put(src);
                }
                dst.flip();
                src = dst;
            }
            bmp = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888);
            bmp.copyPixelsFromBuffer(src);
        }
        try {
            ByteArrayOutputStream buf = new ByteArrayOutputStream();
            if (!bmp.compress(png ? Bitmap.CompressFormat.PNG : Bitmap.CompressFormat.JPEG, 88, buf))
                throw new IOException("encode failed");
            return buf.toByteArray();
        } finally { bmp.recycle(); }
    }
    private static void run(String[] args) throws Exception {
        Context ctx = shellContext();
        DisplayManager dm = ctx.getSystemService(DisplayManager.class);
        int w = Integer.parseInt(args[1]), h = Integer.parseInt(args[2]), dpi = Integer.parseInt(args[3]);
        HandlerThread io = new HandlerThread("aiadb-frames");
        io.start();
        ImageReader ir = ImageReader.newInstance(w, h, PixelFormat.RGBA_8888, 4);
        ir.setOnImageAvailableListener(reader -> {
            synchronized (LOCK) {
                Image next = reader.acquireLatestImage();
                if (next != null) {
                    if (latest != null) latest.close();
                    latest = next;
                    LOCK.notifyAll();
                }
            }
        }, new Handler(io.getLooper()));
        // AOSP hidden flags SUPPORTS_TOUCH, DESTROY_CONTENT_ON_REMOVAL and TRUSTED.
        int flags = DisplayManager.VIRTUAL_DISPLAY_FLAG_OWN_CONTENT_ONLY | 64 | 256 | 1024;
        VirtualDisplay vd = dm.createVirtualDisplay(args[0], w, h, dpi, ir.getSurface(), flags);
        if (vd == null) throw new IOException("VirtualDisplay creation denied");
        try {
            int id = vd.getDisplay().getDisplayId();
            if (id <= 0) throw new IOException("refusing non-virtual target");
            packet("ready", Integer.toString(id).getBytes("UTF-8"));
            BufferedReader in = new BufferedReader(new InputStreamReader(System.in, "UTF-8"));
            String cmd;
            while ((cmd = in.readLine()) != null && !cmd.equals("quit")) {
                if (!vd.getDisplay().isValid()) throw new IOException("display released");
                if (cmd.equals("ping")) packet("pong", new byte[0]);
                else if (cmd.equals("png") || cmd.equals("jpg")) packet(cmd, frame(cmd.equals("png")));
                else throw new IOException("unknown command");
            }
        } finally {
            vd.release();
            ir.setOnImageAvailableListener(null, null);
            io.quitSafely();
            io.join(1000);
            synchronized (LOCK) { if (latest != null) latest.close(); }
            ir.close();
        }
    }
    public static void main(String[] args) {
        try { run(args); }
        catch (Throwable t) { t.printStackTrace(System.err); System.exit(1); }
        System.exit(0);
    }
}
