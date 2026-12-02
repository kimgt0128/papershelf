#import <Foundation/Foundation.h>
#import <CoreML/CoreML.h>

static void inspect(MLComputePlan *plan, MLModelStructureProgramBlock *block, NSString *partition) {
    for (MLModelStructureProgramOperation *op in block.operations) {
        MLComputePlanDeviceUsage *use = [plan computeDeviceUsageForMLProgramOperation:op];
        NSString *device = use ? NSStringFromClass([use.preferredComputeDevice class]) : @"unknown";
        printf("%s,%s,%s\n",partition.UTF8String,op.operatorName.UTF8String,device.UTF8String);
        for (MLModelStructureProgramBlock *child in op.blocks) inspect(plan,child,partition);
    }
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc<2) return 2;
        printf("partition,operator,preferredDevice\n");
        MLModelConfiguration *config = [MLModelConfiguration new];
        config.computeUnits = MLComputeUnitsCPUAndGPU;
        for (int i=1;i<argc;i++) {
            NSURL *url=[NSURL fileURLWithPath:[NSString stringWithUTF8String:argv[i]]];
            dispatch_semaphore_t done=dispatch_semaphore_create(0);
            __block BOOL success=NO;
            [MLComputePlan loadContentsOfURL:url configuration:config completionHandler:^(MLComputePlan *plan, NSError *error) {
                if (plan.modelStructure.program) {
                    for (MLModelStructureProgramFunction *f in plan.modelStructure.program.functions.allValues)
                        inspect(plan,f.block,url.URLByDeletingLastPathComponent.lastPathComponent);
                    success=YES;
                } else if (plan.modelStructure.neuralNetwork) {
                    for (MLModelStructureNeuralNetworkLayer *layer in plan.modelStructure.neuralNetwork.layers) {
                        MLComputePlanDeviceUsage *usage = [plan computeDeviceUsageForNeuralNetworkLayer:layer];
                        NSString *device = usage ? NSStringFromClass([usage.preferredComputeDevice class]) : @"unknown";
                        printf("%s,%s,%s\n",url.URLByDeletingLastPathComponent.lastPathComponent.UTF8String,layer.type.UTF8String,device.UTF8String);
                    }
                    success=YES;
                } else fprintf(stderr,"%s\n",error.description.UTF8String ?: "No model structure");
                dispatch_semaphore_signal(done);
            }];
            if (dispatch_semaphore_wait(done,dispatch_time(DISPATCH_TIME_NOW,60LL*NSEC_PER_SEC)) || !success) return 1;
        }
    }
    return 0;
}
