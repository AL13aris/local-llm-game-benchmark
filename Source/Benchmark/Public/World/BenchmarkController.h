#pragma once
#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "BenchmarkTypes.h"
#include "BenchmarkController.generated.h"
class UBenchmarkConfigData;
class UBenchmarkRunnerSubsystem;
class UBenchmarkControlWidget;
class UBenchmarkMetricsComponent;
UCLASS()
class BENCHMARK_API ABenchmarkController : public AActor
{
    GENERATED_BODY()
  public:
    ABenchmarkController();
    UPROPERTY(EditAnywhere, Category = "Benchmark") TObjectPtr<UBenchmarkConfigData> ConfigAsset;

  protected:
    virtual void BeginPlay() override;
    virtual void EndPlay(const EEndPlayReason::Type Reason) override;

  private:
    UPROPERTY() TObjectPtr<UBenchmarkRunnerSubsystem> Runner;
    UPROPERTY() TObjectPtr<UBenchmarkControlWidget> Widget;
    UPROPERTY() TObjectPtr<UBenchmarkMetricsComponent> Metrics;
    bool bQuitWhenFinished = false;
    void Finished(bool Success, const FString &Directory);
};
