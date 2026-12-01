#pragma once
#include "CoreMinimal.h"
#include "Components/ActorComponent.h"
#include "BenchmarkMetricsComponent.generated.h"
class UBenchmarkRunnerSubsystem;
UCLASS(ClassGroup = (Benchmark), meta = (BlueprintSpawnableComponent))
class BENCHMARK_API UBenchmarkMetricsComponent : public UActorComponent
{
    GENERATED_BODY()
  public:
    UBenchmarkMetricsComponent();
    void AttachRunner(UBenchmarkRunnerSubsystem *Value);
    void Flush();
    virtual void TickComponent(float Delta, ELevelTick Type,
                               FActorComponentTickFunction *TickFunction) override;
    virtual void EndPlay(const EEndPlayReason::Type Reason) override;

  private:
    UPROPERTY() TObjectPtr<UBenchmarkRunnerSubsystem> Runner;
    FString Buffer, Directory;
    int32 Samples = 0;
    double Previous = -1;
};
