#import <Cocoa/Cocoa.h>

static NSString *MonitorBaseURL(void) {
    NSString *url = [[NSUserDefaults standardUserDefaults] stringForKey:@"MonitorBaseURL"];
    if (url.length == 0) url = @"http://router.local:8080";
    while ([url hasSuffix:@"/"]) {
        url = [url substringToIndex:url.length - 1];
    }
    return url;
}

@interface AppDelegate : NSObject <NSApplicationDelegate>
@property (nonatomic, strong) NSStatusItem *statusItem;
@property (nonatomic, strong) NSMenu *menu;
@property (nonatomic, copy) NSString *source;
@property (nonatomic, assign) BOOL busy;
@property (nonatomic, assign) BOOL refreshing;
@property (nonatomic, strong) NSTimer *timer;
@end

@implementation AppDelegate

- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
    self.source = @"unknown";
    [self setupStatusItem];
    [self buildMenu];
    [self updateUI];
    [self reconcileLayout];
    self.timer = [NSTimer scheduledTimerWithTimeInterval:10.0 target:self selector:@selector(timerFired:) userInfo:nil repeats:YES];
    [[NSNotificationCenter defaultCenter] addObserver:self
                                             selector:@selector(screenParametersChanged:)
                                                 name:NSApplicationDidChangeScreenParametersNotification
                                               object:nil];
}

- (void)setupStatusItem {
    self.statusItem = [[NSStatusBar systemStatusBar] statusItemWithLength:NSVariableStatusItemLength];
    NSStatusBarButton *button = self.statusItem.button;
    button.target = self;
    button.action = @selector(statusClicked);
    [button sendActionOn:(NSEventMaskLeftMouseUp | NSEventMaskRightMouseUp)];
    button.imagePosition = NSImageLeading;
    button.font = [NSFont systemFontOfSize:11 weight:NSFontWeightMedium];
}

- (void)screenParametersChanged:(NSNotification *)notification {
    // Mirror/restore changes the main display. Recreate the status item so
    // it attaches to the new menu bar instead of staying on the old display.
    if (self.statusItem) {
        [[NSStatusBar systemStatusBar] removeStatusItem:self.statusItem];
        self.statusItem = nil;
    }
    [self setupStatusItem];
    [self updateUI];
    [self reconcileLayout];
}

- (void)buildMenu {
    self.menu = [[NSMenu alloc] init];
    NSMenuItem *refresh = [[NSMenuItem alloc] initWithTitle:@"Refresh Status" action:@selector(menuRefresh) keyEquivalent:@"r"];
    refresh.target = self;
    [self.menu addItem:refresh];
    NSMenuItem *open = [[NSMenuItem alloc] initWithTitle:@"Open Switch Page" action:@selector(menuOpen) keyEquivalent:@"o"];
    open.target = self;
    [self.menu addItem:open];
    [self.menu addItem:[NSMenuItem separatorItem]];
    NSMenuItem *linux = [[NSMenuItem alloc] initWithTitle:@"Switch to Linux" action:@selector(menuLinux) keyEquivalent:@"1"];
    linux.target = self;
    [self.menu addItem:linux];
    NSMenuItem *mac = [[NSMenuItem alloc] initWithTitle:@"Switch to macOS" action:@selector(menuMac) keyEquivalent:@"2"];
    mac.target = self;
    [self.menu addItem:mac];
    NSMenuItem *repair = [[NSMenuItem alloc] initWithTitle:@"Repair Display Layout" action:@selector(menuRepair) keyEquivalent:@"l"];
    repair.target = self;
    [self.menu addItem:repair];
    [self.menu addItem:[NSMenuItem separatorItem]];
    NSMenuItem *quit = [[NSMenuItem alloc] initWithTitle:@"Quit" action:@selector(menuQuit) keyEquivalent:@"q"];
    quit.target = self;
    [self.menu addItem:quit];
}

- (void)statusClicked {
    NSEvent *event = [NSApp currentEvent];
    if (event.type == NSEventTypeRightMouseUp) {
        NSStatusBarButton *button = self.statusItem.button;
        [self.menu popUpMenuPositioningItem:nil
                                 atLocation:NSMakePoint(0, button.bounds.size.height + 4)
                                     inView:button];
        return;
    }
    [self toggle];
}

- (void)toggle {
    NSString *target = [self.source isEqualToString:@"linux"] ? @"mac" : @"linux";
    [self switchTo:target];
}

- (void)switchTo:(NSString *)target {
    if (self.busy) return;
    self.busy = YES;
    [self updateUI];
    [self log:[NSString stringWithFormat:@"action %@", target]];
    [self requestAction:target completion:^(NSDictionary *dict) {
        self.busy = NO;
        [self applyDict:dict];
        [self log:[NSString stringWithFormat:@"action %@ -> %@ %@", target, self.source, dict[@"message"] ?: @""]];
    }];
}

- (void)applyDict:(NSDictionary *)dict {
    NSString *newSource = dict[@"source"];
    if (![newSource isKindOfClass:[NSString class]] || newSource.length == 0) newSource = @"unknown";
    self.source = newSource;
    [self updateUI];
    NSString *msg = dict[@"message"];
    if ([msg isKindOfClass:[NSString class]] && msg.length > 0) {
        self.statusItem.button.toolTip = [self tooltipWithExtra:msg];
    }
}

- (void)reconcileLayout {
    // Called at launch and whenever the monitor auto-scans (for example
    // after the Linux host suspends). Repairs a Mac layout left mirrored.
    if (self.busy) return;
    self.busy = YES;
    [self updateUI];
    [self log:@"action reconcile"];
    [self requestAction:@"reconcile" completion:^(NSDictionary *dict) {
        self.busy = NO;
        [self applyDict:dict];
        [self refresh];
    }];
}

- (void)refresh {
    if (self.busy || self.refreshing) return;
    self.refreshing = YES;
    [self requestAction:@"status" completion:^(NSDictionary *dict) {
        self.refreshing = NO;
        NSString *newSource = dict[@"source"];
        if (![newSource isKindOfClass:[NSString class]] || newSource.length == 0) newSource = @"unknown";
        if (![newSource isEqualToString:self.source]) {
            self.source = newSource;
            [self log:[NSString stringWithFormat:@"status source=%@", newSource]];
        }
        [self updateUI];
    }];
}

- (void)requestAction:(NSString *)action completion:(void (^)(NSDictionary *))completion {
    NSString *urlString = [NSString stringWithFormat:@"%@/cgi-bin/monitor?action=%@", MonitorBaseURL(), action];
    NSURL *url = [NSURL URLWithString:urlString];
    NSMutableURLRequest *request = [NSMutableURLRequest requestWithURL:url];
    request.cachePolicy = NSURLRequestReloadIgnoringLocalCacheData;
    request.timeoutInterval = [action isEqualToString:@"status"] ? 15.0 : 95.0;
    NSURLSessionDataTask *task = [[NSURLSession sharedSession] dataTaskWithRequest:request
        completionHandler:^(NSData *data, NSURLResponse *response, NSError *error) {
            NSDictionary *dict = nil;
            if (data && !error) {
                id obj = [NSJSONSerialization JSONObjectWithData:data options:0 error:NULL];
                if ([obj isKindOfClass:[NSDictionary class]]) dict = obj;
            }
            if (!dict) dict = @{@"source": @"unknown", @"message": @"Cannot reach the router"};
            dispatch_async(dispatch_get_main_queue(), ^{
                completion(dict);
            });
        }];
    [task resume];
}

- (void)updateUI {
    NSStatusBarButton *button = self.statusItem.button;
    if (!button) return;
    if (self.busy) {
        button.image = nil;
        button.title = @" …";
        button.toolTip = @"Switching display input…";
        return;
    }
    BOOL on = [self.source isEqualToString:@"linux"];
    BOOL off = [self.source isEqualToString:@"mac"];
    button.image = [self switchImageOn:on known:(on || off)];
    button.title = on ? @" Linux" : (off ? @" macOS" : @" ?");
    button.toolTip = [self tooltipWithExtra:nil];
}

- (NSString *)tooltipWithExtra:(NSString *)extra {
    NSString *state;
    if ([self.source isEqualToString:@"linux"]) state = @"Display: Linux (click to switch to macOS)";
    else if ([self.source isEqualToString:@"mac"]) state = @"Display: macOS (click to switch to Linux)";
    else state = @"Display state unknown (click to try Linux)";
    if (extra.length > 0) return [NSString stringWithFormat:@"%@\n%@", state, extra];
    return state;
}

- (NSImage *)switchImageOn:(BOOL)on known:(BOOL)known {
    NSImage *image = [[NSImage alloc] initWithSize:NSMakeSize(38, 20)];
    [image lockFocus];
    NSColor *bg;
    if (!known) {
        bg = [NSColor colorWithCalibratedWhite:0.45 alpha:0.9];
    } else if (on) {
        bg = [NSColor colorWithCalibratedRed:0.20 green:0.83 blue:0.60 alpha:1.0];
    } else {
        bg = [NSColor colorWithCalibratedWhite:0.55 alpha:0.95];
    }
    [bg setFill];
    [[NSBezierPath bezierPathWithRoundedRect:NSMakeRect(1, 1, 36, 18) xRadius:9 yRadius:9] fill];
    [[NSColor whiteColor] setFill];
    CGFloat knobX = on ? 20 : 2;
    [[NSBezierPath bezierPathWithOvalInRect:NSMakeRect(knobX, 2, 16, 16)] fill];
    [image unlockFocus];
    [image setTemplate:NO];
    return image;
}

- (void)log:(NSString *)message {
    fprintf(stderr, "%s\n", message.UTF8String);
    fflush(stderr);
}

- (void)timerFired:(NSTimer *)timer { [self refresh]; }
- (void)menuRefresh { [self refresh]; }
- (void)menuLinux { [self switchTo:@"linux"]; }
- (void)menuMac { [self switchTo:@"mac"]; }
- (void)menuRepair { [self reconcileLayout]; }
- (void)menuOpen { [[NSWorkspace sharedWorkspace] openURL:[NSURL URLWithString:[NSString stringWithFormat:@"%@/monitor.html", MonitorBaseURL()]]]; }
- (void)menuQuit { [NSApp terminate:nil]; }

@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        NSApplication *app = [NSApplication sharedApplication];
        AppDelegate *delegate = [[AppDelegate alloc] init];
        app.delegate = delegate;
        [app run];
    }
    return 0;
}
