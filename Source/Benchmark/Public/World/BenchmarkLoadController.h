#pragma once
#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "BenchmarkLoadController.generated.h"
UCLASS()
class BENCHMARK_API ABenchmarkLoadController : public AActor
{
    GENERATED_BODY()
  public:
    UPROPERTY(EditAnywhere, Category = "Benchmark", meta = (ClampMin = "0", ClampMax = "10000"))
    int32 ActorCount = 0;
    UPROPERTY(EditAnywhere, Category = "Benchmark") float Spacing = 180.f;
    UFUNCTION(BlueprintCallable, Category = "Benchmark") void RebuildLoad();
    int32 GetActualCount() const
    {
        return Spawned.Num();
    }

  protected:
    virtual void BeginPlay() override;
    virtual void EndPlay(const EEndPlayReason::Type Reason) override;

  private:
    UPROPERTY() TArray<TObjectPtr<AActor>> Spawned;
};
