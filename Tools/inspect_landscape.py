"""Run with UE PythonScript commandlet in the standalone Benchmark project."""
import unreal
import json
import pathlib

root = pathlib.Path(unreal.Paths.project_dir())
subsystem = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
result = []
for name in ['/Game/DreamscapeSeries/DreamscapeCastle/Maps/DemoScene_Bundle_Relight',
             '/Game/DreamscapeSeries/DreamscapeCastle/Maps/Separate/DemoScene_MountainsRelight',
             '/Game/DreamscapeSeries/DreamscapeCastle/Maps/Separate/DemoScene_BanditEncampment']:
    ok = subsystem.load_level(name)
    actors = unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors()
    landscapes = [a for a in actors if isinstance(a, unreal.LandscapeProxy)]
    cameras = [a for a in actors if isinstance(a, unreal.CameraActor)]
    meshes = [c for a in actors for c in a.get_components_by_class(unreal.StaticMeshComponent) if c.static_mesh]
    result.append(dict(map=name, loaded=ok, actors=len(actors), landscapes=len(landscapes), meshes=len(meshes),
        unique_meshes=len(set(c.static_mesh.get_path_name() for c in meshes)),
        landscape_info=[dict(name=a.get_name(), location=str(a.get_actor_location()), bounds=str(a.get_actor_bounds(False))) for a in landscapes],
        cameras=[dict(name=a.get_name(), location=str(a.get_actor_location()), rotation=str(a.get_actor_rotation())) for a in cameras]))
    (root/'Saved/landscape_castle_inspection.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    unreal.log('BENCHMARK_MAP_INSPECTED '+name)
