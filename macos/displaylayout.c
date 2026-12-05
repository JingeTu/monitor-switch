#include <ApplicationServices/ApplicationServices.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define LAYOUT "/tmp/monitor-switch-layout"

typedef struct {
    unsigned ext, bi;
    int ex, ey, ew, eh;
    int bx, by, bw, bh;
    int mw, mh, mpw, mph;
    double mrefresh;
} Layout;

static int find_displays(CGDirectDisplayID *builtin, CGDirectDisplayID *external) {
    CGDirectDisplayID ids[16];
    uint32_t n = 0;
    if (CGGetOnlineDisplayList(16, ids, &n) != kCGErrorSuccess) return 0;
    *builtin = 0;
    *external = 0;
    for (uint32_t i = 0; i < n; i++) {
        if (CGDisplayIsBuiltin(ids[i])) *builtin = ids[i];
        else *external = ids[i];
    }
    return (*builtin != 0 && *external != 0);
}

static int external_ready(CGDirectDisplayID *bi_out, CGDirectDisplayID *ext_out) {
    CGDirectDisplayID bi, ext;
    if (!find_displays(&bi, &ext)) return 0;
    if (bi_out) *bi_out = bi;
    if (ext_out) *ext_out = ext;
    return CGDisplayIsActive(ext) && !CGDisplayIsAsleep(ext);
}

static int wait_external(int seconds) {
    int i;
    for (i = 0; i < seconds * 10; i++) {
        if (external_ready(NULL, NULL)) return 0;
        usleep(100000);
    }
    return 1;
}

static CFArrayRef copy_modes(CGDirectDisplayID d) {
    CFStringRef key = kCGDisplayShowDuplicateLowResolutionModes;
    CFDictionaryRef opts = CFDictionaryCreate(NULL, (const void **)&key,
        (const void **)&kCFBooleanTrue, 1,
        &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFArrayRef modes = CGDisplayCopyAllDisplayModes(d, opts);
    CFRelease(opts);
    return modes;
}

/* Match logical width/height; prefer the requested backing pixel size and refresh. */
static CGDisplayModeRef find_mode(CGDirectDisplayID d, int w, int h, int pw, int ph, double refresh) {
    CFArrayRef modes = copy_modes(d);
    if (!modes) return NULL;
    CGDisplayModeRef best = NULL;
    int best_score = -1;
    for (CFIndex i = 0; i < CFArrayGetCount(modes); i++) {
        CGDisplayModeRef m = (CGDisplayModeRef)CFArrayGetValueAtIndex(modes, i);
        int mw = (int)CGDisplayModeGetWidth(m);
        int mh = (int)CGDisplayModeGetHeight(m);
        if (mw != w || mh != h) continue;
        int score = 1;
        if (pw > 0 && (int)CGDisplayModeGetPixelWidth(m) == pw &&
            (int)CGDisplayModeGetPixelHeight(m) == ph) score += 10;
        double r = CGDisplayModeGetRefreshRate(m);
        if (refresh > 0 && fabs(r - refresh) < 0.6) score += 5;
        if (score > best_score) { best = m; best_score = score; }
    }
    if (best) CFRetain(best);
    CFRelease(modes);
    return best;
}

static void list(void) {
    CGDirectDisplayID ids[16];
    uint32_t n = 0;
    CGGetOnlineDisplayList(16, ids, &n);
    printf("online_count=%u main=%u\n", n, CGMainDisplayID());
    for (uint32_t i = 0; i < n; i++) {
        CGDirectDisplayID d = ids[i];
        CGRect b = CGDisplayBounds(d);
        CGDisplayModeRef m = CGDisplayCopyDisplayMode(d);
        printf("id=%u builtin=%d active=%d asleep=%d mirror=%u main=%d bounds=%.0f,%.0f %.0fx%.0f",
               d, CGDisplayIsBuiltin(d), CGDisplayIsActive(d), CGDisplayIsAsleep(d),
               CGDisplayMirrorsDisplay(d), CGDisplayIsMain(d),
               b.origin.x, b.origin.y, b.size.width, b.size.height);
        if (m) {
            printf(" mode=%zux%zu px=%zux%zu@%.0f",
                   CGDisplayModeGetWidth(m), CGDisplayModeGetHeight(m),
                   CGDisplayModeGetPixelWidth(m), CGDisplayModeGetPixelHeight(m),
                   CGDisplayModeGetRefreshRate(m));
            CFRelease(m);
        }
        printf("\n");
    }
}

/* Machine-readable summary used by the router CGI to verify a repair. */
static void state(void) {
    CGDirectDisplayID bi, ext;
    if (!find_displays(&bi, &ext)) {
        printf("builtin=0 external=0 ext_active=0 ext_asleep=1 mirrored=0 ext_main=0 main=%u\n",
               CGMainDisplayID());
        return;
    }
    printf("builtin=%u external=%u ext_active=%d ext_asleep=%d mirrored=%d ext_main=%d main=%u\n",
           bi, ext, CGDisplayIsActive(ext), CGDisplayIsAsleep(ext),
           CGDisplayMirrorsDisplay(ext) == bi, CGDisplayIsMain(ext), CGMainDisplayID());
}

static void save_layout(CGDirectDisplayID ext, CGDirectDisplayID bi) {
    CGRect e = CGDisplayBounds(ext), b = CGDisplayBounds(bi);
    CGDisplayModeRef m = CGDisplayCopyDisplayMode(ext);
    int mw = 0, mh = 0, mpw = 0, mph = 0;
    double mr = 0;
    if (m) {
        mw = (int)CGDisplayModeGetWidth(m);
        mh = (int)CGDisplayModeGetHeight(m);
        mpw = (int)CGDisplayModeGetPixelWidth(m);
        mph = (int)CGDisplayModeGetPixelHeight(m);
        mr = CGDisplayModeGetRefreshRate(m);
        CFRelease(m);
    }
    FILE *f = fopen(LAYOUT, "w");
    if (!f) return;
    fprintf(f, "%u %d %d %d %d %u %d %d %d %d %d %d %d %d %.3f\n",
            ext, (int)e.origin.x, (int)e.origin.y, (int)e.size.width, (int)e.size.height,
            bi, (int)b.origin.x, (int)b.origin.y, (int)b.size.width, (int)b.size.height,
            mw, mh, mpw, mph, mr);
    fclose(f);
}

static int read_layout(Layout *L) {
    FILE *f = fopen(LAYOUT, "r");
    if (!f) return 0;
    int n = fscanf(f, "%u %d %d %d %d %u %d %d %d %d %d %d %d %d %lf",
                   &L->ext, &L->ex, &L->ey, &L->ew, &L->eh,
                   &L->bi, &L->bx, &L->by, &L->bw, &L->bh,
                   &L->mw, &L->mh, &L->mpw, &L->mph, &L->mrefresh);
    fclose(f);
    return n >= 10;
}

static int mirror(void) {
    CGDirectDisplayID bi, ext;
    if (!find_displays(&bi, &ext)) { printf("no builtin/external\n"); return 2; }
    if (CGDisplayMirrorsDisplay(ext) == bi) { printf("already mirrored\n"); return 0; }
    if (!CGDisplayIsActive(ext) || CGDisplayIsAsleep(ext)) {
        printf("external not active\n");
        return 3;
    }

    save_layout(ext, bi);
    CGDisplayConfigRef cfg;
    CGError e = CGBeginDisplayConfiguration(&cfg);
    if (e != kCGErrorSuccess) { printf("begin err=%d\n", e); return 1; }
    e = CGConfigureDisplayMirrorOfDisplay(cfg, ext, bi);
    if (e != kCGErrorSuccess) {
        printf("mirror err=%d\n", e);
        CGCancelDisplayConfiguration(cfg);
        return 1;
    }
    e = CGCompleteDisplayConfiguration(cfg, kCGConfigurePermanently);
    if (e != kCGErrorSuccess) { printf("complete err=%d\n", e); return 1; }
    if (CGDisplayMirrorsDisplay(ext) != bi) { printf("mirror not applied\n"); return 1; }
    printf("mirror ok ext=%u builtin=%u\n", ext, bi);
    return 0;
}

static int restore(void) {
    CGDirectDisplayID bi, ext;
    if (!find_displays(&bi, &ext)) { printf("no builtin/external\n"); return 2; }

    /*
     * The monitor may have just switched back and the external display may
     * still be waking up. CGConfigure* fails on an inactive display, so wait
     * for it instead of trusting the caller's sleep. A mirrored external
     * display reports active=0 while it is mirrored, so do not wait in that
     * case: unmirroring is what brings it back.
     */
    int was_mirrored = CGDisplayMirrorsDisplay(ext) != kCGNullDirectDisplay;
    if (!was_mirrored && (!CGDisplayIsActive(ext) || CGDisplayIsAsleep(ext))) {
        if (wait_external(8) != 0) {
            printf("external not ready\n");
            return 3;
        }
        if (!find_displays(&bi, &ext)) { printf("no builtin/external\n"); return 2; }
        was_mirrored = CGDisplayMirrorsDisplay(ext) != kCGNullDirectDisplay;
    }

    Layout L;
    memset(&L, 0, sizeof(L));
    int have_layout = read_layout(&L);
    if (!have_layout) {
        /* No saved layout: keep the current geometry/mode. */
        CGRect e = CGDisplayBounds(ext), b = CGDisplayBounds(bi);
        L.ex = (int)e.origin.x; L.ey = (int)e.origin.y;
        L.ew = (int)e.size.width; L.eh = (int)e.size.height;
        L.bx = (int)b.origin.x; L.by = (int)b.origin.y;
        L.bw = (int)b.size.width; L.bh = (int)b.size.height;
        CGDisplayModeRef cur = CGDisplayCopyDisplayMode(ext);
        if (cur) {
            L.mw = (int)CGDisplayModeGetWidth(cur);
            L.mh = (int)CGDisplayModeGetHeight(cur);
            L.mpw = (int)CGDisplayModeGetPixelWidth(cur);
            L.mph = (int)CGDisplayModeGetPixelHeight(cur);
            L.mrefresh = CGDisplayModeGetRefreshRate(cur);
            CFRelease(cur);
        }
    }

    /*
     * IMPORTANT: always use the display IDs from find_displays(). The IDs in
     * the saved file can be stale after the monitor re-enumerates (for
     * example after the Linux host suspends and the monitor auto-scans).
     * Using a stale ID makes every CGConfigure* call fail, and the old code
     * still reported success because it only checked the final complete call.
     */
    CGDisplayModeRef mode = NULL;
    if (L.mw > 0) mode = find_mode(ext, L.mw, L.mh, L.mpw, L.mph, L.mrefresh);
    if (!mode) mode = CGDisplayCopyDisplayMode(ext);

    int failed = 0;
    CGDisplayConfigRef cfg;
    CGError e = CGBeginDisplayConfiguration(&cfg);
    if (e != kCGErrorSuccess) {
        printf("begin err=%d\n", e);
        if (mode) CFRelease(mode);
        return 1;
    }

    if (was_mirrored) {
        e = CGConfigureDisplayMirrorOfDisplay(cfg, ext, kCGNullDirectDisplay);
        printf("unmirror err=%d\n", e);
        if (e != kCGErrorSuccess) failed = 1;
    }
    if (!failed && mode) {
        e = CGConfigureDisplayWithDisplayMode(cfg, ext, mode, NULL);
        printf("mode err=%d\n", e);
        if (e != kCGErrorSuccess) failed = 1;
    }
    if (!failed) {
        e = CGConfigureDisplayOrigin(cfg, ext, L.ex, L.ey);
        printf("origin ext err=%d\n", e);
        if (e != kCGErrorSuccess) failed = 1;
    }
    if (!failed) {
        e = CGConfigureDisplayOrigin(cfg, bi, L.bx, L.by);
        printf("origin builtin err=%d\n", e);
        if (e != kCGErrorSuccess) failed = 1;
    }

    if (failed) {
        CGCancelDisplayConfiguration(cfg);
        if (mode) CFRelease(mode);
        printf("restore failed before commit\n");
        return 1;
    }

    e = CGCompleteDisplayConfiguration(cfg, kCGConfigurePermanently);
    printf("restore result=%d\n", e);
    if (mode) CFRelease(mode);
    if (e != kCGErrorSuccess) return 1;

    if (CGDisplayMirrorsDisplay(ext) != kCGNullDirectDisplay) {
        printf("still mirrored after restore\n");
        return 1;
    }
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) { printf("usage: %s list|state|mirror|restore\n", argv[0]); return 2; }
    if (!strcmp(argv[1], "list")) { list(); return 0; }
    if (!strcmp(argv[1], "state")) { state(); return 0; }
    if (!strcmp(argv[1], "mirror")) { int r = mirror(); list(); return r; }
    if (!strcmp(argv[1], "restore") || !strcmp(argv[1], "extend")) {
        int r = restore(); list(); return r;
    }
    printf("unknown command\n");
    return 2;
}
