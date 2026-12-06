#import <Foundation/Foundation.h>
#import <CoreGraphics/CoreGraphics.h>
#import <ApplicationServices/ApplicationServices.h>
#import <dlfcn.h>
#import <math.h>
#import <unistd.h>

// MultitouchSupport contact frame. Only the first contact and the finger
// count are used; macOS 26's full struct is larger than this, but data[0]
// and nFingers are stable (verified with a probe).
typedef struct {
    int32_t frame;
    double timestamp;
    int32_t identifier;
    int32_t state;
    int32_t foo3;
    int32_t foo4;
    float normalized_x;
    float normalized_y;
    float size;
} Finger;

typedef int (*MTContactCallback)(int device, Finger *data, int nFingers, double timestamp, int frame);
typedef void *(*MTDeviceCreateListFn)(void);
typedef void (*MTRegisterContactFrameCallbackFn)(void *device, MTContactCallback callback);
typedef void (*MTDeviceStartFn)(void *device, int unknown);

static NSString *const kLogPath = @"/tmp/h-workspace-swipe.log";

// Key codes and flags used by the tested Ctrl+Alt+Up/Down injection.
static const CGKeyCode kKeyCtrl = 59;
static const CGKeyCode kKeyOption = 58;
static const CGKeyCode kKeyDownArrow = 125;
static const CGKeyCode kKeyUpArrow = 126;
static const CGEventFlags kFlagCtrl = kCGEventFlagMaskControl;
static const CGEventFlags kFlagAlt = kCGEventFlagMaskAlternate;

static void logLine(NSString *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    NSString *msg = [[NSString alloc] initWithFormat:fmt arguments:ap];
    va_end(ap);

    NSDateFormatter *formatter = [[NSDateFormatter alloc] init];
    formatter.dateFormat = @"yyyy-MM-dd HH:mm:ss.SSS";
    NSString *line = [NSString stringWithFormat:@"[%@] %@\n",
                                                [formatter stringFromDate:[NSDate date]], msg];

    FILE *file = fopen(kLogPath.fileSystemRepresentation, "a");
    if (file) {
        fputs(line.UTF8String, file);
        fclose(file);
    }
    fputs(line.UTF8String, stderr);
}

// ---------------------------------------------------------------------------
// Active screen detection
// ---------------------------------------------------------------------------

static NSString *readAirName(void)
{
    NSString *path = [NSHomeDirectory() stringByAppendingPathComponent:@"Library/Deskflow/Deskflow.conf"];
    NSString *content = [NSString stringWithContentsOfFile:path
                                                  encoding:NSUTF8StringEncoding
                                                     error:NULL];
    if (content.length == 0) {
        return nil;
    }
    for (NSString *rawLine in [content componentsSeparatedByString:@"\n"]) {
        NSString *line = [rawLine stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceCharacterSet]];
        if ([line hasPrefix:@"computerName="]) {
            return [line substringFromIndex:@"computerName=".length];
        }
    }
    return nil;
}

// Returns @"H" when the last Synergy switch after the most recent core start
// targeted a screen other than the Mac; otherwise @"air".
static NSString *activeScreen(void)
{
    NSString *airName = readAirName();
    if (airName.length == 0) {
        return @"air";
    }

    NSFileHandle *handle = [NSFileHandle fileHandleForReadingAtPath:@"/tmp/synergy-server.out"];
    if (handle == nil) {
        return @"air";
    }
    unsigned long long size = [handle seekToEndOfFile];
    unsigned long long start = size > 1024 * 1024 ? size - 1024 * 1024 : 0;
    [handle seekToFileOffset:start];
    NSData *data = [handle readDataToEndOfFile];
    [handle closeFile];
    NSString *text = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
    if (text.length == 0) {
        return @"air";
    }

    NSArray<NSString *> *lines = [text componentsSeparatedByString:@"\n"];
    NSInteger lastStart = -1;
    for (NSInteger i = 0; i < (NSInteger)lines.count; i++) {
        if ([lines[i] containsString:@"starting core"]) {
            lastStart = i;
        }
    }

    NSString *target = nil;
    NSInteger begin = lastStart >= 0 ? lastStart + 1 : 0;
    for (NSInteger i = begin; i < (NSInteger)lines.count; i++) {
        NSString *line = lines[i];
        NSRange fromRange = [line rangeOfString:@"switch from \""];
        if (fromRange.location == NSNotFound) {
            continue;
        }
        NSUInteger searchFrom = NSMaxRange(fromRange);
        NSRange toRange = [line rangeOfString:@"\" to \""
                                      options:0
                                        range:NSMakeRange(searchFrom, line.length - searchFrom)];
        if (toRange.location == NSNotFound) {
            continue;
        }
        NSUInteger dstStart = NSMaxRange(toRange);
        NSRange endQuote = [line rangeOfString:@"\""
                                       options:0
                                         range:NSMakeRange(dstStart, line.length - dstStart)];
        if (endQuote.location == NSNotFound) {
            continue;
        }
        target = [line substringWithRange:NSMakeRange(dstStart, endQuote.location - dstStart)];
    }

    if (target.length == 0) {
        return @"air";
    }
    return [target isEqualToString:airName] ? @"air" : @"H";
}

// ---------------------------------------------------------------------------
// Key injection
// ---------------------------------------------------------------------------

static void postKey(CGEventSourceRef source, CGKeyCode key, bool down, CGEventFlags flags)
{
    CGEventRef event = CGEventCreateKeyboardEvent(source, key, down);
    CGEventSetFlags(event, flags);
    CGEventPost(kCGHIDEventTap, event);
    CFRelease(event);
    usleep(15000);
}

// CTRL+arrow, and optionally CTRL+ALT+arrow. The HID system event source is
// required: Synergy's event tap ignores modifier flags posted by a private
// event source.
static void postCombo(CGKeyCode arrow, bool withAlt)
{
    CGEventSourceRef source = CGEventSourceCreate(kCGEventSourceStateHIDSystemState);
    if (source == NULL) {
        logLine(@"CGEventSourceCreate failed");
        return;
    }
    CGEventFlags arrowFlags = withAlt ? (kFlagCtrl | kFlagAlt) : kFlagCtrl;
    postKey(source, kKeyCtrl, true, kFlagCtrl);
    if (withAlt) {
        postKey(source, kKeyOption, true, kFlagCtrl | kFlagAlt);
    }
    postKey(source, arrow, true, arrowFlags);
    postKey(source, arrow, false, arrowFlags);
    if (withAlt) {
        postKey(source, kKeyOption, false, kFlagCtrl);
    }
    postKey(source, kKeyCtrl, false, 0);
    CFRelease(source);
}

// ---------------------------------------------------------------------------
// Gesture detection
// ---------------------------------------------------------------------------

static int gActive = 0;
static int gValid = 0;
static double gStartTime = 0;
static double gStartX = 0;
static double gStartY = 0;
static double gLastX = 0;
static double gLastY = 0;
static double gCooldownUntil = 0;

static int contactCallback(int device, Finger *data, int nFingers, double timestamp, int frame)
{
    (void)device;
    (void)timestamp;
    (void)frame;

    double now = CFAbsoluteTimeGetCurrent();

    if (!gActive) {
        if (nFingers == 3) {
            gActive = 1;
            gValid = (now >= gCooldownUntil);
            gStartTime = now;
            gStartX = data[0].normalized_x;
            gStartY = data[0].normalized_y;
            gLastX = gStartX;
            gLastY = gStartY;
        }
        return 0;
    }

    if (nFingers > 3) {
        // A fourth contact means this is not a three-finger gesture.
        gValid = 0;
        return 0;
    }
    if (nFingers == 3) {
        gLastX = data[0].normalized_x;
        gLastY = data[0].normalized_y;
        return 0;
    }

    // Fewer than three contacts: the gesture ended.
    gActive = 0;
    if (!gValid) {
        return 0;
    }

    double duration = now - gStartTime;
    double dx = gLastX - gStartX;
    double dy = gLastY - gStartY;

    if (duration <= 0.6 && fabs(dy) >= 0.15 && fabs(dy) > 1.2 * fabs(dx)) {
        bool up = dy > 0;
        NSString *screen = activeScreen();
        if ([screen isEqualToString:@"H"]) {
            postCombo(up ? kKeyUpArrow : kKeyDownArrow, true);
            logLine(@"gesture active=H dy=%+.3f dx=%+.3f dur=%.2f action=workspace-%@",
                    dy, dx, duration, up ? @"up" : @"down");
        } else {
            postCombo(up ? kKeyUpArrow : kKeyDownArrow, false);
            logLine(@"gesture active=air dy=%+.3f dx=%+.3f dur=%.2f action=%@",
                    dy, dx, duration, up ? @"mission-control" : @"app-expose");
        }
        gCooldownUntil = now + 0.6;
    } else {
        logLine(@"ignore dy=%+.3f dx=%+.3f dur=%.2f", dy, dx, duration);
    }
    return 0;
}

// ---------------------------------------------------------------------------
// Main
// ---------------------------------------------------------------------------

int main(int argc, char *argv[])
{
    @autoreleasepool {
        if (argc > 1 && strcmp(argv[1], "--status") == 0) {
            NSString *air = readAirName();
            printf("airName=%s active=%s trusted=%d\n",
                   air.length ? air.UTF8String : "(none)",
                   activeScreen().UTF8String,
                   AXIsProcessTrusted() ? 1 : 0);
            return 0;
        }

        void *handle = dlopen(
            "/System/Library/PrivateFrameworks/MultitouchSupport.framework/MultitouchSupport",
            RTLD_LAZY);
        if (handle == NULL) {
            logLine(@"dlopen MultitouchSupport failed: %s", dlerror());
            return 1;
        }

        MTDeviceCreateListFn createList = (MTDeviceCreateListFn)dlsym(handle, "MTDeviceCreateList");
        MTRegisterContactFrameCallbackFn registerCallback =
            (MTRegisterContactFrameCallbackFn)dlsym(handle, "MTRegisterContactFrameCallback");
        MTDeviceStartFn deviceStart = (MTDeviceStartFn)dlsym(handle, "MTDeviceStart");
        if (createList == NULL || registerCallback == NULL || deviceStart == NULL) {
            logLine(@"MultitouchSupport symbols missing");
            return 1;
        }

        CFArrayRef devices = (CFArrayRef)createList();
        CFIndex deviceCount = devices ? CFArrayGetCount(devices) : 0;
        logLine(@"starting air=%@ devices=%ld trusted=%d",
                readAirName(), (long)deviceCount, AXIsProcessTrusted() ? 1 : 0);

        for (CFIndex i = 0; i < deviceCount; i++) {
            void *device = (void *)CFArrayGetValueAtIndex(devices, i);
            registerCallback(device, contactCallback);
            deviceStart(device, 0);
        }

        [[NSRunLoop currentRunLoop] run];
    }
    return 0;
}
