using System;
using System.Drawing;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;

public class StudioMatte {
    // Same two exposures and integer arithmetic as the reference implementation.
    // Packed ARGB reads let a black/white pair bypass alpha and colour division.
    private static int Channel(int value, int alpha) {
        int v = (value * 255 + alpha / 2) / alpha;
        return v > 255 ? 255 : v;
    }
    public static int[] Save(string dark, string light, string dest) {
        using (var b = new Bitmap(dark))
        using (var w = new Bitmap(light)) {
            int width = b.Width, height = b.Height;
            if (width != w.Width || height != w.Height) throw new ArgumentException("Different exposure sizes");
            var rect = new Rectangle(0, 0, width, height);
            int[] buffer = new int[checked(width * height)];
            int[] row = new int[width];
            int left = width, top = height, right = -1, bottom = -1;
            var black = b.LockBits(rect, ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
            try {
                var white = w.LockBits(rect, ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
                try {
                    for (int y = 0; y < height; ++y) {
                        int offset = y * width;
                        Marshal.Copy(IntPtr.Add(black.Scan0, y * black.Stride), buffer, offset, width);
                        Marshal.Copy(IntPtr.Add(white.Scan0, y * white.Stride), row, 0, width);
                        for (int x = 0; x < width; ++x) {
                            int i = offset + x;
                            int lo = buffer[i] & 0xffffff;
                            int hi = row[x] & 0xffffff;
                            if (lo == 0 && hi == 0xffffff) { buffer[i] = 0; continue; }
                            if (lo == hi) { buffer[i] = lo | (255 << 24); }
                            else {
                                int cb = lo & 255, cg = (lo >> 8) & 255, cr = lo >> 16;
                                int diff = (hi & 255) + ((hi >> 8) & 255) + (hi >> 16) - cb - cg - cr;
                                int a = 255 - (diff + 1) / 3;
                                if (a < 2) { buffer[i] = lo; continue; }
                                if (a >= 255) buffer[i] = lo | (255 << 24);
                                else buffer[i] = (a << 24) | (Channel(cr, a) << 16) | (Channel(cg, a) << 8) | Channel(cb, a);
                            }
                            if (x < left) left = x;
                            if (x > right) right = x;
                            if (y < top) top = y;
                            bottom = y;
                        }
                    }
                } finally { w.UnlockBits(white); }
            } finally { b.UnlockBits(black); }
            if (right < left) return new int[0];
            int cw = right - left + 1, ch = bottom - top + 1;
            using (var cropped = new Bitmap(cw, ch, PixelFormat.Format32bppArgb)) {
                var data = cropped.LockBits(new Rectangle(0, 0, cw, ch), ImageLockMode.WriteOnly, PixelFormat.Format32bppArgb);
                try {
                    for (int y = 0; y < ch; ++y)
                        Marshal.Copy(buffer, (y + top) * width + left, IntPtr.Add(data.Scan0, y * data.Stride), cw);
                } finally { cropped.UnlockBits(data); }
                cropped.Save(dest, ImageFormat.Png);
            }
            return new[] { left, top, cw, ch };
        }
    }

    // One worker behind the native renderer. Only paths cross the thread boundary.
    public static System.Threading.Tasks.Task<int[]> Begin(string dark, string light, string path) {
        return System.Threading.Tasks.Task.Run<int[]>(() => Save(dark, light, path));
    }
}
