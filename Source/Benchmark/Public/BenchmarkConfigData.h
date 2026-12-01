#pragma once
#include "CoreMinimal.h"
#include "Engine/DataAsset.h"
#include "BenchmarkTypes.h"
#include "BenchmarkConfigData.generated.h"

UCLASS(BlueprintType)
class BENCHMARK_API UBenchmarkConfigData : public UDataAsset
{
    GENERATED_BODY()
  public:
    UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Benchmark") FBenchmarkSettings Settings;
    static bool Validate(const FBenchmarkSettings &Value, FString &Error);
    static TArray<FBenchmarkTask> BuildTasks(const FBenchmarkSettings &Value);
};
