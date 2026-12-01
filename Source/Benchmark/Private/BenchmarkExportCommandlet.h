#pragma once
#include "Commandlets/Commandlet.h"
#include "BenchmarkExportCommandlet.generated.h"

// Exports requests with the same task builder and protocol used by the in-game runner.
UCLASS()
class UBenchmarkExportCommandlet : public UCommandlet
{
    GENERATED_BODY()
public:
    UBenchmarkExportCommandlet();
    virtual int32 Main(const FString& Params) override;
};
