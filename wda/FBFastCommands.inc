/**
 * FBFastCommands — On-device ultra-low-latency fast-path for iphone-agent.
 *
 * Bypasses WDA's session lookup, per-touch activeApplication XPC stall,
 * forced 2.0s animationCoolOffTimeout quiescence wait, PNG+Base64 screenshot
 * round-trip, and N+1 element_rect calls for text tapping.
 */

#if !TARGET_OS_TV && !TARGET_OS_WATCH

@import UniformTypeIdentifiers;
#import <UIKit/UIKit.h>
#import <mach/mach_time.h>
#import <stdatomic.h>

#import "FBAlert.h"
#import "FBCommandHandler.h"
#import "FBCommandStatus.h"
#import "FBConfiguration.h"
#import "FBElementTypeTransformer.h"
#import "FBResponsePayload.h"
#import "FBScreen.h"
#import "FBScreenshot.h"
#import "FBUnattachedAppLauncher.h"
#import "FBXCTestDaemonsProxy.h"
#import "FBXCElementSnapshot.h"
#import "RouteResponse.h"
#import "XCPointerEventPath.h"
#import "XCSynthesizedEventRecord.h"
#import "XCTMessagingChannel_RunnerToDaemon-Protocol.h"
#import "XCUIApplication.h"
#import "XCUIApplication+FBHelpers.h"
#import "XCUIApplication+FBQuiescence.h"
#import "XCUIDevice.h"
#import "XCUIDevice+FBHelpers.h"
#import "XCUIElement+FBTyping.h"
#import "XCUIElement+FBUtilities.h"
#import "XCUIScreen.h"

static inline double FBFastNowMs(void)
{
  return (double)clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) / 1e6;
}

static volatile NSInteger gFastCachedOrient = UIInterfaceOrientationPortrait;
static volatile double gFastOrientTsMs = 0.0;
static volatile NSInteger gFastCachedW = 420;
static volatile NSInteger gFastCachedH = 912;

static inline UIInterfaceOrientation FBFastRefreshOrientation(BOOL force)
{
  double now = FBFastNowMs();
  if (!NSThread.isMainThread || (!force && gFastOrientTsMs > 0.0 && (now - gFastOrientTsMs) < 3000.0)) {
    return (UIInterfaceOrientation)gFastCachedOrient;
  }
  UIInterfaceOrientation orient = UIInterfaceOrientationPortrait;
  switch (XCUIDevice.sharedDevice.orientation) {
    case UIDeviceOrientationLandscapeLeft:
      orient = UIInterfaceOrientationLandscapeRight;
      break;
    case UIDeviceOrientationLandscapeRight:
      orient = UIInterfaceOrientationLandscapeLeft;
      break;
    case UIDeviceOrientationPortraitUpsideDown:
      orient = UIInterfaceOrientationPortraitUpsideDown;
      break;
    default:
      orient = UIInterfaceOrientationPortrait;
      break;
  }
  gFastCachedOrient = orient;
  gFastOrientTsMs = now;
  return orient;
}

static inline UIInterfaceOrientation FBFastCurrentOrientation(void)
{
  return FBFastRefreshOrientation(NO);
}

static BOOL FBFastSynthesizeEvent(XCSynthesizedEventRecord *record, NSError **error)
{
  __block atomic_bool done = false;
  __block NSError *innerError = nil;
  CFRunLoopRef rl = CFRunLoopGetCurrent();
  void (^finish)(NSError *) = ^(NSError *invokeError) {
    if (nil != invokeError) {
      innerError = invokeError;
    }
    atomic_store(&done, true);
    CFRunLoopWakeUp(rl);
  };

  id<XCTMessagingChannel_RunnerToDaemon> proxy = [FBXCTestDaemonsProxy testRunnerProxy];
  if (proxy != nil && [(NSObject *)proxy respondsToSelector:@selector(_XCT_synthesizeEvent:implicitConfirmationInterval:completion:)]) {
    [proxy _XCT_synthesizeEvent:record
   implicitConfirmationInterval:0.0
                     completion:^(NSError *invokeError) {
      finish(invokeError);
    }];
  } else {
    [[XCUIDevice.sharedDevice eventSynthesizer] synthesizeEvent:record completion:^(BOOL success, NSError *invokeError) {
      finish(invokeError);
    }];
  }
  while (!atomic_load(&done)) {
    CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.005, true);
  }
  if (nil != innerError) {
    if (error) {
      *error = innerError;
    }
    return NO;
  }
  return YES;
}

static BOOL FBFastTypeDirect(NSString *text, NSUInteger typingSpeed, NSError **error)
{
  XCSynthesizedEventRecord *eventRecord = [[XCSynthesizedEventRecord alloc] initWithName:@"Fast Type"];
  XCPointerEventPath *ep = [[XCPointerEventPath alloc] initForTextInput];
  [ep typeText:text atOffset:0.0 typingSpeed:typingSpeed shouldRedact:NO];
  [eventRecord addPointerEventPath:ep];
  return FBFastSynthesizeEvent(eventRecord, error);
}

static inline CGSize FBFastScreenPointSize(CGFloat *outScale)
{
  XCUIScreen *main = [FBScreen currentScreenWithError:nil] ?: XCUIScreen.mainScreen;
  CGFloat scale = main.scale > 0 ? main.scale : 3.0;
  if (outScale) {
    *outScale = scale;
  }
  CGRect b = main.bounds;
  CGFloat w = CGRectGetWidth(b) / scale;
  CGFloat h = CGRectGetHeight(b) / scale;
  UIInterfaceOrientation orient = FBFastCurrentOrientation();
  BOOL isLandscape = UIInterfaceOrientationIsLandscape(orient);
  CGSize sz = (isLandscape && h > w) ? CGSizeMake(h, w) : CGSizeMake(w, h);
  if (sz.width > 0 && sz.height > 0) {
    gFastCachedW = (NSInteger)llround(sz.width);
    gFastCachedH = (NSInteger)llround(sz.height);
  }
  return sz;
}

static BOOL FBFastIsInteractiveType(XCUIElementType t)
{
  switch (t) {
    case XCUIElementTypeButton:
    case XCUIElementTypeLink:
    case XCUIElementTypeCell:
    case XCUIElementTypeTextField:
    case XCUIElementTypeSecureTextField:
    case XCUIElementTypeSearchField:
    case XCUIElementTypeTextView:
    case XCUIElementTypeSwitch:
    case XCUIElementTypeSlider:
    case XCUIElementTypeTab:
    case XCUIElementTypeIcon:
    case XCUIElementTypeMenuItem:
    case XCUIElementTypeSegmentedControl:
    case XCUIElementTypePicker:
    case XCUIElementTypePickerWheel:
    case XCUIElementTypeKey:
    case XCUIElementTypeStepper:
      return YES;
    default:
      return NO;
  }
}

static NSString *FBFastCleanStr(id _Nullable raw, NSUInteger maxLen)
{
  if (nil == raw || raw == NSNull.null) {
    return @"";
  }
  NSString *s = [raw isKindOfClass:NSString.class] ? (NSString *)raw : [raw description];
  if (s.length == 0) {
    return @"";
  }
  if ([s rangeOfCharacterFromSet:NSCharacterSet.newlineCharacterSet].location != NSNotFound) {
    s = [[s componentsSeparatedByCharactersInSet:NSCharacterSet.newlineCharacterSet] componentsJoinedByString:@" "];
  }
  if (s.length > maxLen) {
    s = [[s substringToIndex:maxLen] stringByAppendingString:@"…"];
  }
  return s;
}

static BOOL FBFastSynthesizeTap(CGFloat x, CGFloat y, double holdMs, NSInteger count, double gapMs, NSError **error)
{
  double holdSec = MAX(0.005, holdMs / 1000.0);
  double gapSec = MAX(0.02, gapMs / 1000.0);
  NSInteger taps = MAX(1, MIN(count, 5));
  UIInterfaceOrientation orient = FBFastCurrentOrientation();
  XCSynthesizedEventRecord *event = [[XCSynthesizedEventRecord alloc] initWithName:@"Fast Tap"
                                                              interfaceOrientation:orient];
  CGPoint pt = CGPointMake(x, y);
  double offset = 0.0;
  for (NSInteger i = 0; i < taps; i++) {
    XCPointerEventPath *path = [[XCPointerEventPath alloc] initForTouchAtPoint:pt offset:offset];
    if (holdSec > 0.05) {
      [path moveToPoint:pt atOffset:offset + holdSec];
    }
    [path liftUpAtOffset:offset + holdSec];
    [event addPointerEventPath:path];
    offset += holdSec + gapSec;
  }
  return FBFastSynthesizeEvent(event, error);
}

static BOOL FBFastSynthesizeSwipe(NSArray * _Nullable points,
                                  CGFloat x1, CGFloat y1, CGFloat x2, CGFloat y2,
                                  double durationMs, double holdMs, double holdEndMs,
                                  NSError **error)
{
  UIInterfaceOrientation orient = FBFastCurrentOrientation();
  XCSynthesizedEventRecord *event = [[XCSynthesizedEventRecord alloc] initWithName:@"Fast Swipe"
                                                              interfaceOrientation:orient];
  XCPointerEventPath *path = nil;
  double endOffset = 0.0;

  if ([points isKindOfClass:NSArray.class] && points.count >= 2) {
    NSArray *p0 = points[0];
    CGPoint startPt = CGPointMake([p0[0] doubleValue], [p0[1] doubleValue]);
    double t0 = p0.count >= 3 ? MAX(0.0, [p0[2] doubleValue] / 1000.0) : 0.0;
    path = [[XCPointerEventPath alloc] initForTouchAtPoint:startPt offset:t0];
    endOffset = t0;
    for (NSUInteger i = 1; i < points.count; i++) {
      NSArray *pi = points[i];
      if (![pi isKindOfClass:NSArray.class] || pi.count < 2) {
        continue;
      }
      CGPoint pt = CGPointMake([pi[0] doubleValue], [pi[1] doubleValue]);
      double ti = pi.count >= 3 ? ([pi[2] doubleValue] / 1000.0) : (endOffset + 0.016);
      if (ti <= endOffset) {
        ti = endOffset + 0.008;
      }
      [path moveToPoint:pt atOffset:ti];
      endOffset = ti;
    }
    double holdEndSec = MAX(0.0, holdEndMs / 1000.0);
    [path liftUpAtOffset:endOffset + holdEndSec];
  } else {
    double holdSec = MAX(0.0, holdMs / 1000.0);
    double durSec = MAX(0.03, durationMs / 1000.0);
    double holdEndSec = MAX(0.0, holdEndMs / 1000.0);
    CGPoint startPt = CGPointMake(x1, y1);
    CGPoint endPt = CGPointMake(x2, y2);
    path = [[XCPointerEventPath alloc] initForTouchAtPoint:startPt offset:0.0];
    if (holdSec > 0.001) {
      [path moveToPoint:startPt atOffset:holdSec];
    }
    [path moveToPoint:endPt atOffset:holdSec + durSec];
    [path liftUpAtOffset:holdSec + durSec + holdEndSec];
  }

  [event addPointerEventPath:path];
  return FBFastSynthesizeEvent(event, error);
}

static BOOL FBFastSynthesizeScroll(NSString *direction, double amount, double durationMs, NSError **error)
{
  CGSize sz = FBFastScreenPointSize(NULL);
  double a = MAX(0.1, MIN(amount, 0.9));
  double dx = 0, dy = 0;
  if ([direction isEqualToString:@"down"]) {
    dy = -1;
  } else if ([direction isEqualToString:@"up"]) {
    dy = 1;
  } else if ([direction isEqualToString:@"left"]) {
    dx = 1;
  } else if ([direction isEqualToString:@"right"]) {
    dx = -1;
  } else {
    dy = -1;
  }
  double cx = sz.width / 2.0;
  double cy = sz.height / 2.0;
  return FBFastSynthesizeSwipe(nil,
                               cx - dx * sz.width * a / 2.0,
                               cy - dy * sz.height * a / 2.0,
                               cx + dx * sz.width * a / 2.0,
                               cy + dy * sz.height * a / 2.0,
                               durationMs > 0 ? durationMs : 240.0,
                               0.0,
                               0.0,
                               error);
}

static id<FBXCElementSnapshot> _Nullable FBFastActiveSnapshot(XCUIApplication * _Nullable *outApp, NSError **error)
{
  XCUIApplication *app = XCUIApplication.fb_activeApplication;
  if (nil == app) {
    return nil;
  }
  app.fb_shouldWaitForQuiescence = NO;
  if (outApp) {
    *outApp = app;
  }
  return (id<FBXCElementSnapshot>)[app snapshotWithError:error];
}

static void FBFastWalkTree(id<FBXCElementSnapshot> snap,
                           CGSize screenSize,
                           NSInteger depth,
                           NSInteger maxDepth,
                           NSInteger maxLines,
                           BOOL includeElements,
                           NSMutableArray<NSString *> *lines,
                           NSMutableArray<NSDictionary *> * _Nullable elements,
                           BOOL *outHasAlert)
{
  if (nil == snap || depth > maxDepth || (NSInteger)lines.count >= maxLines) {
    return;
  }
  XCUIElementType etype = snap.elementType;
  if (etype == XCUIElementTypeAlert || etype == XCUIElementTypeSheet) {
    *outHasAlert = YES;
  }

  CGRect f = snap.frame;
  BOOL onScreen = f.size.width > 0 && f.size.height > 0 &&
                  CGRectGetMaxX(f) > 0 && CGRectGetMaxY(f) > 0 &&
                  f.origin.x < screenSize.width && f.origin.y < screenSize.height;

  NSInteger nextDepth = depth;
  if (onScreen && etype != XCUIElementTypeApplication && etype != XCUIElementTypeWindow) {
    NSString *label = FBFastCleanStr(snap.label, 120);
    if (label.length == 0) {
      label = FBFastCleanStr(snap.title, 120);
    }
    if (label.length == 0) {
      label = FBFastCleanStr(snap.identifier, 120);
    }
    NSString *val = FBFastCleanStr(snap.value, 100);
    if ([val isEqualToString:label]) {
      val = @"";
    }
    if (label.length > 0 || val.length > 0 || FBFastIsInteractiveType(etype)) {
      NSString *typeName = [FBElementTypeTransformer shortStringWithElementType:etype];
      NSInteger cx = (NSInteger)llround(f.origin.x + f.size.width / 2.0);
      NSInteger cy = (NSInteger)llround(f.origin.y + f.size.height / 2.0);
      NSInteger w = (NSInteger)llround(f.size.width);
      NSInteger h = (NSInteger)llround(f.size.height);
      BOOL enabled = snap.enabled;

      NSMutableString *line = [NSMutableString stringWithCapacity:96];
      NSInteger indent = MIN(depth, 6);
      for (NSInteger i = 0; i < indent; i++) {
        [line appendString:@"  "];
      }
      [line appendFormat:@"[%@]", typeName];
      if (label.length > 0) {
        [line appendFormat:@" \"%@\"", label];
      }
      if (val.length > 0) {
        [line appendFormat:@" value=\"%@\"", val];
      }
      if (!enabled) {
        [line appendString:@" (disabled)"];
      }
      [line appendFormat:@" @(%ld,%ld) %ldx%ld", (long)cx, (long)cy, (long)w, (long)h];
      [lines addObject:line];

      if (includeElements && elements != nil) {
        [elements addObject:@{
          @"t": typeName,
          @"l": label,
          @"v": val,
          @"x": @(cx),
          @"y": @(cy),
          @"w": @(w),
          @"h": @(h),
          @"e": @(enabled),
        }];
      }
      nextDepth = depth + 1;
    }
  }

  for (id<FBXCElementSnapshot> child in snap.children) {
    if ((NSInteger)lines.count >= maxLines) {
      break;
    }
    FBFastWalkTree(child, screenSize, nextDepth, maxDepth, maxLines, includeElements, lines, elements, outHasAlert);
  }
}

static BOOL FBFastStringMatches(NSString * _Nullable candidate, NSString *query, BOOL exact)
{
  if (candidate.length == 0) {
    return NO;
  }
  if (exact) {
    return [candidate caseInsensitiveCompare:query] == NSOrderedSame;
  }
  return [candidate rangeOfString:query options:NSCaseInsensitiveSearch].location != NSNotFound;
}

static void FBFastCollectMatches(id<FBXCElementSnapshot> snap,
                                 NSString *query,
                                 BOOL exact,
                                 CGSize screenSize,
                                 NSInteger depth,
                                 NSMutableArray<NSDictionary *> *hits)
{
  if (nil == snap || depth > 40) {
    return;
  }
  XCUIElementType etype = snap.elementType;
  CGRect f = snap.frame;
  if (etype != XCUIElementTypeApplication && etype != XCUIElementTypeWindow &&
      f.size.width > 0 && f.size.height > 0) {
    CGFloat cx = f.origin.x + f.size.width / 2.0;
    CGFloat cy = f.origin.y + f.size.height / 2.0;
    if (cx >= 0 && cx <= screenSize.width && cy >= 0 && cy <= screenSize.height) {
      NSString *label = FBFastCleanStr(snap.label, 200);
      NSString *title = FBFastCleanStr(snap.title, 200);
      NSString *ident = FBFastCleanStr(snap.identifier, 200);
      NSString *val = FBFastCleanStr(snap.value, 200);
      NSString *matched = nil;
      if (FBFastStringMatches(label, query, exact)) {
        matched = label;
      } else if (FBFastStringMatches(title, query, exact)) {
        matched = title;
      } else if (FBFastStringMatches(ident, query, exact)) {
        matched = ident;
      } else if (FBFastStringMatches(val, query, exact)) {
        matched = val;
      }
      if (matched != nil) {
        [hits addObject:@{
          @"x": @(f.origin.x),
          @"y": @(f.origin.y),
          @"w": @(f.size.width),
          @"h": @(f.size.height),
          @"area": @(f.size.width * f.size.height),
          @"text": matched,
          @"type": [FBElementTypeTransformer shortStringWithElementType:etype],
        }];
      }
    }
  }
  for (id<FBXCElementSnapshot> child in snap.children) {
    FBFastCollectMatches(child, query, exact, screenSize, depth + 1, hits);
  }
}

static NSArray<NSDictionary *> *FBFastFindOnScreenText(NSString *query, BOOL exact, CGSize screenSize, NSError **error)
{
  id<FBXCElementSnapshot> root = FBFastActiveSnapshot(NULL, error);
  if (nil == root) {
    return @[];
  }
  NSMutableArray<NSDictionary *> *hits = [NSMutableArray array];
  FBFastCollectMatches(root, query, exact, screenSize, 0, hits);
  [hits sortUsingComparator:^NSComparisonResult(NSDictionary *a, NSDictionary *b) {
    NSInteger ay = (NSInteger)llround([a[@"y"] doubleValue]);
    NSInteger by = (NSInteger)llround([b[@"y"] doubleValue]);
    if (ay != by) {
      return ay < by ? NSOrderedAscending : NSOrderedDescending;
    }
    double aa = [a[@"area"] doubleValue];
    double ba = [b[@"area"] doubleValue];
    if (aa == ba) return NSOrderedSame;
    return aa < ba ? NSOrderedAscending : NSOrderedDescending;
  }];
  return hits;
}

static BOOL FBFastSafeTapPoint(NSDictionary *rect, CGSize screenSize, CGPoint *outPt)
{
  double rx = [rect[@"x"] doubleValue];
  double ry = [rect[@"y"] doubleValue];
  double rw = [rect[@"w"] doubleValue];
  double rh = [rect[@"h"] doubleValue];
  double top = MAX(ry, 0.0);
  double bottom = MIN(ry + rh, screenSize.height - 34.0);
  if (bottom - top < 6.0) {
    return NO;
  }
  *outPt = CGPointMake(rx + rw / 2.0, (top + bottom) / 2.0);
  return YES;
}

static NSDictionary *FBFastBuildTreeDict(NSInteger maxLines, NSInteger maxDepth, BOOL includeElements)
{
  double t0 = FBFastNowMs();
  CGSize screenSize = FBFastScreenPointSize(NULL);
  XCUIApplication *app = nil;
  NSError *error = nil;
  id<FBXCElementSnapshot> root = FBFastActiveSnapshot(&app, &error);
  if (nil == root) {
    return @{
      @"ok": @NO,
      @"error": error.localizedDescription ?: @"Unable to snapshot active application",
      @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0),
    };
  }
  NSMutableArray<NSString *> *lines = [NSMutableArray arrayWithCapacity:MIN(maxLines, 256)];
  NSMutableArray<NSDictionary *> *elements = includeElements ? [NSMutableArray arrayWithCapacity:MIN(maxLines, 256)] : nil;
  BOOL hasAlert = NO;
  FBFastWalkTree(root, screenSize, 0, maxDepth, maxLines, includeElements, lines, elements, &hasAlert);

  NSString *bundleId = app.bundleID ?: @"unknown";
  NSString *appLabel = FBFastCleanStr(root.label, 80);
  NSMutableDictionary *res = [@{
    @"ok": @YES,
    @"app": @{@"bundleId": bundleId, @"name": appLabel.length ? appLabel : bundleId},
    @"screen": @[@((NSInteger)llround(screenSize.width)), @((NSInteger)llround(screenSize.height))],
    @"hasAlert": @(hasAlert),
    @"count": @(lines.count),
    @"tree": [lines componentsJoinedByString:@"\n"],
    @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0),
  } mutableCopy];
  if (includeElements && elements != nil) {
    res[@"elements"] = elements;
  }
  return res;
}

static NSDictionary *FBFastExecTapText(NSDictionary *args)
{
  double t0 = FBFastNowMs();
  NSString *text = args[@"text"];
  if (![text isKindOfClass:NSString.class] || text.length == 0) {
    return @{@"ok": @NO, @"error": @"text is required"};
  }
  BOOL exact = [args[@"exact"] boolValue];
  NSInteger index = args[@"index"] ? [args[@"index"] integerValue] : 0;
  double holdMs = args[@"hold_ms"] ? [args[@"hold_ms"] doubleValue] : 20.0;
  NSInteger count = args[@"count"] ? [args[@"count"] integerValue] : 1;
  BOOL scrollIfNeeded = args[@"scroll_if_needed"] ? [args[@"scroll_if_needed"] boolValue] : YES;

  CGSize screenSize = FBFastScreenPointSize(NULL);
  NSError *error = nil;
  NSArray<NSDictionary *> *hits = FBFastFindOnScreenText(text, exact, screenSize, &error);
  if (hits.count == 0) {
    return @{
      @"ok": @NO,
      @"error": error ? error.localizedDescription : [NSString stringWithFormat:@"No visible element matching '%@'", text],
      @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0),
    };
  }
  if (index < 0 || index >= (NSInteger)hits.count) {
    return @{
      @"ok": @NO,
      @"error": [NSString stringWithFormat:@"Only %lu matches for '%@'", (unsigned long)hits.count, text],
      @"matches": @(hits.count),
      @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0),
    };
  }

  NSDictionary *hit = hits[(NSUInteger)index];
  BOOL scrolled = NO;
  double bottomY = [hit[@"y"] doubleValue] + [hit[@"h"] doubleValue];
  if (scrollIfNeeded && bottomY > screenSize.height * 0.9) {
    double dy = MIN([hit[@"y"] doubleValue] + [hit[@"h"] doubleValue] / 2.0 - screenSize.height * 0.5,
                    screenSize.height * 0.4);
    FBFastSynthesizeSwipe(nil, screenSize.width / 2.0, screenSize.height * 0.6,
                          screenSize.width / 2.0, screenSize.height * 0.6 - dy, 260.0, 0.0, 0.0, NULL);
    usleep(350000);
    hits = FBFastFindOnScreenText(text, exact, screenSize, &error);
    if (index >= (NSInteger)hits.count) {
      return @{@"ok": @NO, @"error": @"Element moved out of view after scroll", @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)};
    }
    hit = hits[(NSUInteger)index];
    scrolled = YES;
  }

  CGPoint pt = CGPointZero;
  if (!FBFastSafeTapPoint(hit, screenSize, &pt)) {
    return @{@"ok": @NO, @"error": @"Element is off screen or under home indicator", @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)};
  }

  if (!FBFastSynthesizeTap(pt.x, pt.y, holdMs, count, 60.0, &error)) {
    return @{@"ok": @NO, @"error": error.localizedDescription ?: @"Tap failed", @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)};
  }

  return @{
    @"ok": @YES,
    @"matched": hit[@"text"] ?: text,
    @"x": @((NSInteger)llround(pt.x)),
    @"y": @((NSInteger)llround(pt.y)),
    @"matches": @(hits.count),
    @"scrolled": @(scrolled),
    @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0),
  };
}

static NSDictionary *FBFastExecWait(NSDictionary *args)
{
  double t0 = FBFastNowMs();
  NSString *text = args[@"text"];
  if (![text isKindOfClass:NSString.class] || text.length == 0) {
    return @{@"ok": @NO, @"error": @"text is required"};
  }
  double timeoutSec = args[@"timeout"] ? MAX(0.2, MIN([args[@"timeout"] doubleValue], 60.0)) : 10.0;
  BOOL gone = [args[@"gone"] boolValue];
  BOOL exact = [args[@"exact"] boolValue];
  double intervalMs = args[@"interval_ms"] ? MAX(40.0, MIN([args[@"interval_ms"] doubleValue], 1000.0)) : 120.0;
  double deadline = t0 + timeoutSec * 1000.0;
  CGSize screenSize = FBFastScreenPointSize(NULL);

  while (YES) {
    NSArray<NSDictionary *> *hits = FBFastFindOnScreenText(text, exact, screenSize, NULL);
    if (gone && hits.count == 0) {
      return @{@"ok": @YES, @"found": @NO, @"gone": @YES, @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)};
    }
    if (!gone && hits.count > 0) {
      NSDictionary *h = hits[0];
      CGPoint pt = CGPointMake([h[@"x"] doubleValue] + [h[@"w"] doubleValue] / 2.0,
                               [h[@"y"] doubleValue] + [h[@"h"] doubleValue] / 2.0);
      return @{
        @"ok": @YES,
        @"found": @YES,
        @"matched": h[@"text"] ?: text,
        @"x": @((NSInteger)llround(pt.x)),
        @"y": @((NSInteger)llround(pt.y)),
        @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0),
      };
    }
    if (FBFastNowMs() >= deadline) {
      return @{
        @"ok": @NO,
        @"timeout": @YES,
        @"error": [NSString stringWithFormat:@"Timeout after %.1fs waiting for '%@'", timeoutSec, text],
        @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0),
      };
    }
    usleep((useconds_t)(intervalMs * 1000.0));
  }
}

static NSDictionary *FBFastExecKey(NSString *button)
{
  double t0 = FBFastNowMs();
  NSError *error = nil;
  BOOL ok = NO;
  if ([button isEqualToString:@"home"]) {
    ok = [XCUIDevice.sharedDevice fb_goToHomescreenWithError:&error];
  } else if ([button isEqualToString:@"lock"]) {
    ok = [XCUIDevice.sharedDevice fb_lockScreen:&error];
  } else if ([button isEqualToString:@"unlock"]) {
    ok = [XCUIDevice.sharedDevice fb_unlockScreen:&error];
  } else {
    ok = [XCUIDevice.sharedDevice fb_pressButton:button forDuration:nil error:&error];
  }
  if (!ok) {
    return @{@"ok": @NO, @"error": error.localizedDescription ?: @"Key press failed", @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)};
  }
  return @{@"ok": @YES, @"button": button, @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)};
}

@interface FBFastBinaryPayload : NSObject <FBResponsePayload>
@property (nonatomic, copy, readonly) NSData *data;
@property (nonatomic, copy, readonly) NSString *contentType;
@property (nonatomic, copy, readonly) NSDictionary<NSString *, NSString *> *extraHeaders;
@end

@implementation FBFastBinaryPayload

- (instancetype)initWithData:(NSData *)data
                 contentType:(NSString *)contentType
                extraHeaders:(NSDictionary<NSString *, NSString *> *)extraHeaders
{
  self = [super init];
  if (self) {
    _data = data;
    _contentType = contentType;
    _extraHeaders = extraHeaders;
  }
  return self;
}

- (void)dispatchWithResponse:(RouteResponse *)response
{
  [response setHeader:@"Content-Type" value:self.contentType];
  [self.extraHeaders enumerateKeysAndObjectsUsingBlock:^(NSString *k, NSString *v, BOOL *stop) {
    [response setHeader:k value:v];
  }];
  [response setStatusCode:(HTTPStatusCode)200];
  [response respondWithData:self.data];
}

@end

@interface FBFastCommands : NSObject <FBCommandHandler>
@end

@implementation FBFastCommands

+ (NSArray *)routes
{
  return @[
    [[FBRoute GET:@"/fast/ping"].withoutSession respondWithTarget:self action:@selector(handleFastPing:)],
    [[FBRoute POST:@"/fast/config"].withoutSession.standalone respondWithTarget:self action:@selector(handleFastConfig:)],
    [[FBRoute GET:@"/fast/screen"].withoutSession.standalone respondWithTarget:self action:@selector(handleFastScreen:)],
    [[FBRoute GET:@"/fast/tree"].withoutSession respondWithTarget:self action:@selector(handleFastTree:)],
    [[FBRoute POST:@"/fast/tap"].withoutSession respondWithTarget:self action:@selector(handleFastTap:)],
    [[FBRoute POST:@"/fast/swipe"].withoutSession respondWithTarget:self action:@selector(handleFastSwipe:)],
    [[FBRoute POST:@"/fast/scroll"].withoutSession respondWithTarget:self action:@selector(handleFastScroll:)],
    [[FBRoute POST:@"/fast/type"].withoutSession respondWithTarget:self action:@selector(handleFastType:)],
    [[FBRoute POST:@"/fast/launch"].withoutSession respondWithTarget:self action:@selector(handleFastLaunch:)],
    [[FBRoute POST:@"/fast/key"].withoutSession respondWithTarget:self action:@selector(handleFastKey:)],
    [[FBRoute POST:@"/fast/tap_text"].withoutSession respondWithTarget:self action:@selector(handleFastTapText:)],
    [[FBRoute POST:@"/fast/wait"].withoutSession respondWithTarget:self action:@selector(handleFastWait:)],
    [[FBRoute POST:@"/fast/alert"].withoutSession respondWithTarget:self action:@selector(handleFastAlert:)],
    [[FBRoute POST:@"/fast/batch"].withoutSession respondWithTarget:self action:@selector(handleFastBatch:)],
  ];
}

+ (id<FBResponsePayload>)handleFastPing:(FBRouteRequest *)request
{
  FBFastRefreshOrientation(YES);
  CGFloat scale = 3.0;
  CGSize sz = FBFastScreenPointSize(&scale);
  return FBResponseWithObject(@{
    @"ok": @YES,
    @"fast": @"v1",
    @"w": @((NSInteger)llround(sz.width)),
    @"h": @((NSInteger)llround(sz.height)),
    @"scale": @(scale),
    @"mjpegPort": @(FBConfiguration.sharedInstance.mjpegServerPort),
  });
}

+ (id<FBResponsePayload>)handleFastConfig:(FBRouteRequest *)request
{
  NSDictionary *a = request.arguments;
  FBConfiguration *cfg = FBConfiguration.sharedInstance;
  if (a[@"animationCoolOffTimeout"]) {
    cfg.animationCoolOffTimeout = [a[@"animationCoolOffTimeout"] doubleValue];
  }
  if (a[@"waitForIdleTimeout"]) {
    cfg.waitForIdleTimeout = [a[@"waitForIdleTimeout"] doubleValue];
  }
  if (a[@"mjpegServerFramerate"]) {
    cfg.mjpegServerFramerate = [a[@"mjpegServerFramerate"] unsignedIntegerValue];
  }
  if (a[@"mjpegScalingFactor"]) {
    cfg.mjpegScalingFactor = [a[@"mjpegScalingFactor"] doubleValue];
  }
  if (a[@"mjpegServerScreenshotQuality"]) {
    cfg.mjpegServerScreenshotQuality = [a[@"mjpegServerScreenshotQuality"] unsignedIntegerValue];
  }
  if (a[@"mjpegFixOrientation"]) {
    cfg.mjpegShouldFixOrientation = [a[@"mjpegFixOrientation"] boolValue];
  }
  return FBResponseWithObject(@{
    @"ok": @YES,
    @"animationCoolOffTimeout": @(cfg.animationCoolOffTimeout),
    @"waitForIdleTimeout": @(cfg.waitForIdleTimeout),
    @"mjpegServerFramerate": @(cfg.mjpegServerFramerate),
    @"mjpegScalingFactor": @(cfg.mjpegScalingFactor),
    @"mjpegServerScreenshotQuality": @(cfg.mjpegServerScreenshotQuality),
    @"mjpegFixOrientation": @(cfg.mjpegShouldFixOrientation),
  });
}

+ (id<FBResponsePayload>)handleFastScreen:(FBRouteRequest *)request
{
  double t0 = FBFastNowMs();
  NSError *error = nil;
  XCUIScreen *screen = [FBScreen currentScreenWithError:&error];
  if (nil == screen) {
    return FBResponseWithUnknownErrorFormat(@"Screen unavailable: %@", error.localizedDescription ?: @"unknown");
  }
  CGFloat devScale = screen.scale > 0 ? screen.scale : 3.0;
  double reqScale = request.parameters[@"scale"] ? [request.parameters[@"scale"] doubleValue] : (1.0 / devScale);
  reqScale = MAX(0.1, MIN(1.0, reqScale));
  double quality = request.parameters[@"quality"] ? [request.parameters[@"quality"] doubleValue] : 55.0;
  CGFloat comp = (CGFloat)MAX(0.1, MIN(0.95, quality / 100.0));

  NSData *jpeg = [FBScreenshot takeInOriginalResolutionWithScreenID:screen.displayID
                                                 compressionQuality:comp
                                                                uti:UTTypeJPEG
                                                            timeout:2.0
                                                              error:&error];
  if (nil == jpeg) {
    return FBResponseWithUnknownErrorFormat(@"Screenshot failed: %@", error.localizedDescription ?: @"unknown");
  }

  NSData *outData = jpeg;
  if (reqScale < 0.99) {
    @autoreleasepool {
      UIImage *img = [UIImage imageWithData:jpeg];
      if (img != nil) {
        CGSize target = CGSizeMake(MAX(1.0, round(img.size.width * reqScale)),
                                   MAX(1.0, round(img.size.height * reqScale)));
        dispatch_semaphore_t sem = dispatch_semaphore_create(0);
        __block UIImage *thumb = nil;
        [img prepareThumbnailOfSize:target completionHandler:^(UIImage * _Nullable t) {
          thumb = t;
          dispatch_semaphore_signal(sem);
        }];
        dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(2 * NSEC_PER_SEC)));
        if (thumb != nil) {
          NSData *reencoded = UIImageJPEGRepresentation(thumb, comp);
          if (reencoded != nil) {
            outData = reencoded;
          }
        }
      }
    }
  }

  double ms = FBFastNowMs() - t0;
  return [[FBFastBinaryPayload alloc] initWithData:outData
                                       contentType:@"image/jpeg"
                                      extraHeaders:@{
                                        @"X-Screen-Width": [NSString stringWithFormat:@"%ld", (long)gFastCachedW],
                                        @"X-Screen-Height": [NSString stringWithFormat:@"%ld", (long)gFastCachedH],
                                        @"X-Capture-Ms": [NSString stringWithFormat:@"%.1f", ms],
                                      }];
}

+ (id<FBResponsePayload>)handleFastTree:(FBRouteRequest *)request
{
  NSInteger maxLines = request.parameters[@"max"] ? MAX(10, MIN([request.parameters[@"max"] integerValue], 1000)) : 250;
  NSInteger maxDepth = request.parameters[@"depth"] ? MAX(5, MIN([request.parameters[@"depth"] integerValue], 60)) : 35;
  BOOL includeElements = [request.parameters[@"json"] boolValue];
  return FBResponseWithObject(FBFastBuildTreeDict(maxLines, maxDepth, includeElements));
}

+ (id<FBResponsePayload>)handleFastTap:(FBRouteRequest *)request
{
  double t0 = FBFastNowMs();
  NSDictionary *a = request.arguments;
  if (!a[@"x"] || !a[@"y"]) {
    return FBResponseWithObject(@{@"ok": @NO, @"error": @"x and y are required"});
  }
  double x = [a[@"x"] doubleValue];
  double y = [a[@"y"] doubleValue];
  double holdMs = a[@"hold_ms"] ? [a[@"hold_ms"] doubleValue] : 20.0;
  NSInteger count = a[@"count"] ? [a[@"count"] integerValue] : 1;
  double gapMs = a[@"gap_ms"] ? [a[@"gap_ms"] doubleValue] : 60.0;
  NSError *error = nil;
  BOOL ok = FBFastSynthesizeTap(x, y, holdMs, count, gapMs, &error);
  if (!ok) {
    return FBResponseWithObject(@{@"ok": @NO, @"error": error.localizedDescription ?: @"Tap failed", @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)});
  }
  return FBResponseWithObject(@{@"ok": @YES, @"x": @(x), @"y": @(y), @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)});
}

+ (id<FBResponsePayload>)handleFastSwipe:(FBRouteRequest *)request
{
  double t0 = FBFastNowMs();
  NSDictionary *a = request.arguments;
  NSArray *points = [a[@"points"] isKindOfClass:NSArray.class] ? a[@"points"] : nil;
  NSError *error = nil;
  BOOL ok = FBFastSynthesizeSwipe(points,
                                  [a[@"x1"] doubleValue], [a[@"y1"] doubleValue],
                                  [a[@"x2"] doubleValue], [a[@"y2"] doubleValue],
                                  a[@"duration_ms"] ? [a[@"duration_ms"] doubleValue] : 200.0,
                                  a[@"hold_ms"] ? [a[@"hold_ms"] doubleValue] : 0.0,
                                  a[@"hold_end_ms"] ? [a[@"hold_end_ms"] doubleValue] : 0.0,
                                  &error);
  if (!ok) {
    return FBResponseWithObject(@{@"ok": @NO, @"error": error.localizedDescription ?: @"Swipe failed", @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)});
  }
  return FBResponseWithObject(@{@"ok": @YES, @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)});
}

+ (id<FBResponsePayload>)handleFastScroll:(FBRouteRequest *)request
{
  double t0 = FBFastNowMs();
  NSDictionary *a = request.arguments;
  NSString *dir = [a[@"direction"] isKindOfClass:NSString.class] ? a[@"direction"] : @"down";
  double amount = a[@"amount"] ? [a[@"amount"] doubleValue] : 0.5;
  double durationMs = a[@"duration_ms"] ? [a[@"duration_ms"] doubleValue] : 240.0;
  NSError *error = nil;
  BOOL ok = FBFastSynthesizeScroll(dir, amount, durationMs, &error);
  if (!ok) {
    return FBResponseWithObject(@{@"ok": @NO, @"error": error.localizedDescription ?: @"Scroll failed", @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)});
  }
  return FBResponseWithObject(@{@"ok": @YES, @"direction": dir, @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)});
}

+ (id<FBResponsePayload>)handleFastType:(FBRouteRequest *)request
{
  double t0 = FBFastNowMs();
  NSDictionary *a = request.arguments;
  NSString *text = [a[@"text"] isKindOfClass:NSString.class] ? a[@"text"] : @"";
  BOOL submit = [a[@"submit"] boolValue];
  NSUInteger speed = a[@"speed"] ? MAX(10, MIN([a[@"speed"] unsignedIntegerValue], 300)) : 120;
  NSString *full = submit ? [text stringByAppendingString:@"\n"] : text;
  if (full.length == 0) {
    return FBResponseWithObject(@{@"ok": @YES, @"typed": @0, @"ms": @0});
  }
  NSError *error = nil;
  BOOL ok = FBFastTypeDirect(full, speed, &error);
  if (!ok) {
    return FBResponseWithObject(@{@"ok": @NO, @"error": error.localizedDescription ?: @"Type failed", @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)});
  }
  return FBResponseWithObject(@{@"ok": @YES, @"typed": @(full.length), @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)});
}

+ (id<FBResponsePayload>)handleFastLaunch:(FBRouteRequest *)request
{
  double t0 = FBFastNowMs();
  NSDictionary *a = request.arguments;
  NSString *bundleId = [a[@"bundleId"] isKindOfClass:NSString.class] ? a[@"bundleId"] : nil;
  NSString *url = [a[@"url"] isKindOfClass:NSString.class] ? a[@"url"] : nil;
  NSString *terminateId = [a[@"terminate"] isKindOfClass:NSString.class] ? a[@"terminate"] : nil;

  if (terminateId.length > 0) {
    XCUIApplication *app = [[XCUIApplication alloc] initWithBundleIdentifier:terminateId];
    [app terminate];
    return FBResponseWithObject(@{@"ok": @YES, @"terminated": terminateId, @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)});
  }
  if (url.length > 0) {
    NSError *error = nil;
    BOOL ok = [XCUIDevice.sharedDevice fb_openUrl:url error:&error];
    if (!ok) {
      return FBResponseWithObject(@{@"ok": @NO, @"error": error.localizedDescription ?: @"Open URL failed", @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)});
    }
    return FBResponseWithObject(@{@"ok": @YES, @"url": url, @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)});
  }
  if (bundleId.length > 0) {
    BOOL ok = [FBUnattachedAppLauncher launchAppWithBundleId:bundleId];
    return FBResponseWithObject(@{
      @"ok": @(ok),
      @"bundleId": bundleId,
      @"error": ok ? @"" : @"Failed to launch app",
      @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0),
    });
  }
  return FBResponseWithObject(@{@"ok": @NO, @"error": @"bundleId, url, or terminate is required"});
}

+ (id<FBResponsePayload>)handleFastKey:(FBRouteRequest *)request
{
  NSString *button = [request.arguments[@"button"] isKindOfClass:NSString.class] ? request.arguments[@"button"] : @"home";
  return FBResponseWithObject(FBFastExecKey(button));
}

+ (id<FBResponsePayload>)handleFastTapText:(FBRouteRequest *)request
{
  return FBResponseWithObject(FBFastExecTapText(request.arguments));
}

+ (id<FBResponsePayload>)handleFastWait:(FBRouteRequest *)request
{
  return FBResponseWithObject(FBFastExecWait(request.arguments));
}

+ (id<FBResponsePayload>)handleFastAlert:(FBRouteRequest *)request
{
  double t0 = FBFastNowMs();
  NSDictionary *a = request.arguments;
  NSString *action = [a[@"action"] isKindOfClass:NSString.class] ? a[@"action"] : @"read";
  NSString *button = [a[@"button"] isKindOfClass:NSString.class] ? a[@"button"] : nil;

  @try {
    XCUIApplication *app = XCUIApplication.fb_activeApplication;
    app.fb_shouldWaitForQuiescence = NO;
    FBAlert *alert = [FBAlert alertWithApplication:app];
    if (!alert.isPresent) {
      return FBResponseWithObject(@{@"ok": @YES, @"present": @NO, @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)});
    }
    NSString *text = alert.text ?: @"";
    NSArray *buttons = alert.buttonLabels ?: @[];
    if ([action isEqualToString:@"read"]) {
      return FBResponseWithObject(@{@"ok": @YES, @"present": @YES, @"text": text, @"buttons": buttons, @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)});
    }
    if (button.length > 0) {
      [alert clickAlertButton:button];
    } else if ([action isEqualToString:@"accept"]) {
      [alert accept];
    } else if ([action isEqualToString:@"dismiss"]) {
      [alert dismiss];
    } else {
      return FBResponseWithObject(@{@"ok": @NO, @"error": @"Unknown alert action"});
    }
    return FBResponseWithObject(@{@"ok": @YES, @"present": @YES, @"action": action, @"button": button ?: @"", @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)});
  } @catch (NSException *ex) {
    return FBResponseWithObject(@{@"ok": @NO, @"error": ex.reason ?: ex.name, @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0)});
  }
}

+ (id<FBResponsePayload>)handleFastBatch:(FBRouteRequest *)request
{
  double t0 = FBFastNowMs();
  NSDictionary *a = request.arguments;
  NSArray *steps = [a[@"steps"] isKindOfClass:NSArray.class] ? a[@"steps"] : nil;
  if (steps.count == 0) {
    return FBResponseWithObject(@{@"ok": @NO, @"error": @"steps array is required"});
  }
  BOOL stopOnError = a[@"stop_on_error"] ? [a[@"stop_on_error"] boolValue] : YES;
  NSString *finish = [a[@"finish"] isKindOfClass:NSString.class] ? a[@"finish"] : @"none";

  NSMutableArray<NSDictionary *> *results = [NSMutableArray arrayWithCapacity:steps.count];
  BOOL allOk = YES;

  for (NSDictionary *step in steps) {
    if (![step isKindOfClass:NSDictionary.class]) {
      continue;
    }
    NSString *op = [step[@"op"] isKindOfClass:NSString.class] ? step[@"op"] : @"";
    BOOL optional = [step[@"optional"] boolValue];
    double stepStart = FBFastNowMs();
    NSDictionary *sr = nil;
    NSError *error = nil;

    if ([op isEqualToString:@"tap"]) {
      BOOL ok = FBFastSynthesizeTap([step[@"x"] doubleValue], [step[@"y"] doubleValue],
                                    step[@"hold_ms"] ? [step[@"hold_ms"] doubleValue] : 20.0,
                                    step[@"count"] ? [step[@"count"] integerValue] : 1,
                                    60.0, &error);
      sr = @{@"op": op, @"ok": @(ok), @"error": ok ? @"" : (error.localizedDescription ?: @"tap failed")};
    } else if ([op isEqualToString:@"tap_text"]) {
      NSMutableDictionary *r = [FBFastExecTapText(step) mutableCopy];
      r[@"op"] = op;
      sr = r;
    } else if ([op isEqualToString:@"swipe"]) {
      BOOL ok = FBFastSynthesizeSwipe([step[@"points"] isKindOfClass:NSArray.class] ? step[@"points"] : nil,
                                      [step[@"x1"] doubleValue], [step[@"y1"] doubleValue],
                                      [step[@"x2"] doubleValue], [step[@"y2"] doubleValue],
                                      step[@"duration_ms"] ? [step[@"duration_ms"] doubleValue] : 200.0,
                                      step[@"hold_ms"] ? [step[@"hold_ms"] doubleValue] : 0.0,
                                      step[@"hold_end_ms"] ? [step[@"hold_end_ms"] doubleValue] : 0.0,
                                      &error);
      sr = @{@"op": op, @"ok": @(ok), @"error": ok ? @"" : (error.localizedDescription ?: @"swipe failed")};
    } else if ([op isEqualToString:@"scroll"]) {
      BOOL ok = FBFastSynthesizeScroll([step[@"direction"] isKindOfClass:NSString.class] ? step[@"direction"] : @"down",
                                       step[@"amount"] ? [step[@"amount"] doubleValue] : 0.5,
                                       step[@"duration_ms"] ? [step[@"duration_ms"] doubleValue] : 240.0,
                                       &error);
      sr = @{@"op": op, @"ok": @(ok), @"error": ok ? @"" : (error.localizedDescription ?: @"scroll failed")};
    } else if ([op isEqualToString:@"type"]) {
      NSString *text = [step[@"text"] isKindOfClass:NSString.class] ? step[@"text"] : @"";
      BOOL submit = [step[@"submit"] boolValue];
      NSUInteger speed = step[@"speed"] ? MAX(10, MIN([step[@"speed"] unsignedIntegerValue], 300)) : 120;
      NSString *full = submit ? [text stringByAppendingString:@"\n"] : text;
      BOOL ok = full.length == 0 ? YES : FBFastTypeDirect(full, speed, &error);
      sr = @{@"op": op, @"ok": @(ok), @"error": ok ? @"" : (error.localizedDescription ?: @"type failed")};
    } else if ([op isEqualToString:@"launch"]) {
      NSString *bid = [step[@"bundleId"] isKindOfClass:NSString.class] ? step[@"bundleId"] : @"";
      BOOL ok = bid.length > 0 && [FBUnattachedAppLauncher launchAppWithBundleId:bid];
      sr = @{@"op": op, @"ok": @(ok), @"bundleId": bid};
    } else if ([op isEqualToString:@"url"]) {
      NSString *url = [step[@"url"] isKindOfClass:NSString.class] ? step[@"url"] : @"";
      BOOL ok = url.length > 0 && [XCUIDevice.sharedDevice fb_openUrl:url error:&error];
      sr = @{@"op": op, @"ok": @(ok), @"error": ok ? @"" : (error.localizedDescription ?: @"url failed")};
    } else if ([op isEqualToString:@"key"]) {
      NSMutableDictionary *r = [FBFastExecKey([step[@"button"] isKindOfClass:NSString.class] ? step[@"button"] : @"home") mutableCopy];
      r[@"op"] = op;
      sr = r;
    } else if ([op isEqualToString:@"wait"]) {
      NSMutableDictionary *r = [FBFastExecWait(step) mutableCopy];
      r[@"op"] = op;
      sr = r;
    } else if ([op isEqualToString:@"sleep"]) {
      double ms = MAX(0.0, MIN([step[@"ms"] doubleValue], 10000.0));
      usleep((useconds_t)(ms * 1000.0));
      sr = @{@"op": op, @"ok": @YES};
    } else {
      sr = @{@"op": op, @"ok": @NO, @"error": [NSString stringWithFormat:@"Unknown op '%@'", op]};
    }

    NSMutableDictionary *entry = [sr mutableCopy];
    if (!entry[@"ms"]) {
      entry[@"ms"] = @(round((FBFastNowMs() - stepStart) * 10.0) / 10.0);
    }
    [results addObject:entry];

    BOOL stepOk = [entry[@"ok"] boolValue];
    if (!stepOk && !optional) {
      allOk = NO;
      if (stopOnError) {
        break;
      }
    }
    if (step[@"wait_ms"]) {
      double waitMs = MAX(0.0, MIN([step[@"wait_ms"] doubleValue], 10000.0));
      if (waitMs > 0) {
        usleep((useconds_t)(waitMs * 1000.0));
      }
    }
  }

  NSMutableDictionary *out = [@{
    @"ok": @(allOk),
    @"results": results,
    @"ms": @(round((FBFastNowMs() - t0) * 10.0) / 10.0),
  } mutableCopy];

  if ([finish isEqualToString:@"tree"]) {
    out[@"tree"] = FBFastBuildTreeDict(250, 35, NO);
  }
  return FBResponseWithObject(out);
}

@end

#endif
