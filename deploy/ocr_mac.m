// Local OCR of public CBR scans. Arguments: PDF, first page, last page.
#import <Foundation/Foundation.h>
#import <Vision/Vision.h>
#import <CoreGraphics/CoreGraphics.h>

static NSString *readPage(CGPDFPageRef page) {
    CGRect box = CGPDFPageGetBoxRect(page, kCGPDFMediaBox);
    double scale = 2000.0 / MAX(box.size.width, box.size.height);
    if (!isfinite(scale) || scale <= 0) return nil;
    size_t w = ceil(box.size.width * scale), h = ceil(box.size.height * scale);
    if (!w || !h || w > 2100 || h > 2100) return nil;
    CGColorSpaceRef colors = CGColorSpaceCreateDeviceRGB();
    CGContextRef ctx = CGBitmapContextCreate(NULL, w, h, 8, 0, colors, (CGBitmapInfo)kCGImageAlphaNoneSkipLast);
    CGColorSpaceRelease(colors);
    if (!ctx) return nil;
    CGRect rect = CGRectMake(0, 0, w, h);
    CGContextSetRGBFillColor(ctx, 1, 1, 1, 1);
    CGContextFillRect(ctx, rect);
    CGContextConcatCTM(ctx, CGPDFPageGetDrawingTransform(page, kCGPDFMediaBox, rect, 0, true));
    CGContextDrawPDFPage(ctx, page);
    CGImageRef image = CGBitmapContextCreateImage(ctx);
    CGContextRelease(ctx);
    if (!image) return nil;
    VNRecognizeTextRequest *request = [VNRecognizeTextRequest new];
    request.recognitionLevel = VNRequestTextRecognitionLevelAccurate;
    request.recognitionLanguages = @[@"ru-RU", @"en-US"];
    VNImageRequestHandler *handler = [[VNImageRequestHandler alloc] initWithCGImage:image options:@{}];
    CGImageRelease(image);
    NSError *error = nil;
    if (![handler performRequests:@[request] error:&error]) {
        NSLog(@"%@",error);
        return nil;
    }
    NSMutableArray *lines = [NSMutableArray array];
    for (VNRecognizedTextObservation *line in request.results) {
        VNRecognizedText *candidate = [line topCandidates:1].firstObject;
        if (candidate) [lines addObject:candidate.string];
    }
    return [lines componentsJoinedByString:@" "];
}

int main(int argc, const char **argv) {
    if (argc != 4) return 2;
    @autoreleasepool {
        NSURL *url = [NSURL fileURLWithPath:@(argv[1])];
        CGPDFDocumentRef pdf = CGPDFDocumentCreateWithURL((__bridge CFURLRef)url);
        if (!pdf) return 3;
        int last = MIN(atoi(argv[3]), (int)CGPDFDocumentGetNumberOfPages(pdf));
        for (int i = MAX(1, atoi(argv[2])); i <= last; ++i) {
            @autoreleasepool {
                CGPDFPageRef page = CGPDFDocumentGetPage(pdf, i);
                NSString *text = page ? readPage(page) : nil;
                if (!text) return 4;
                NSData *json = [NSJSONSerialization dataWithJSONObject:@[@(i), text] options:0 error:nil];
                fwrite(json.bytes, 1, json.length, stdout);
                puts("");
                fflush(stdout);
            }
        }
        CGPDFDocumentRelease(pdf);
    }
}
