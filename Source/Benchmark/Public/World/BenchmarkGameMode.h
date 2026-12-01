#pragma once
#include "CoreMinimal.h"
#include "GameFramework/GameModeBase.h"
#include "BenchmarkGameMode.generated.h"
UCLASS()
class BENCHMARK_API ABenchmarkGameMode : public AGameModeBase
{
    GENERATED_BODY()
  public:
    ABenchmarkGameMode();
    virtual void BeginPlay() override;
};
