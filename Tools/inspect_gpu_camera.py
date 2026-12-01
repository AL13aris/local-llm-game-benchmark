import unreal, pathlib, json
unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).load_level('/Game/DreamscapeSeries/DreamscapeTower/Maps/DemoMap')
actors=unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors()
out=[]
for a in actors:
    if isinstance(a, (unreal.PlayerStart, unreal.DirectionalLight, unreal.SkyLight, unreal.SkyAtmosphere)):
        p,r=a.get_actor_location(),a.get_actor_rotation()
        out.append(dict(name=a.get_name(),type=a.get_class().get_name(),position=[p.x,p.y,p.z],rotation=[r.pitch,r.yaw,r.roll]))
pathlib.Path(unreal.Paths.project_dir(),'Saved/gpu_camera.json').write_text(json.dumps(out,indent=2))
