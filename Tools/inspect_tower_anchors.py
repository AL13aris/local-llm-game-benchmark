import unreal,json,pathlib
unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).load_level('/Game/DreamscapeSeries/DreamscapeTower/Maps/DemoMap')
out=[]
for a in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors():
    label=a.get_actor_label()
    for c in a.get_components_by_class(unreal.StaticMeshComponent):
        if c.static_mesh and c.static_mesh.get_name() in ['SM_Tower_Base','SM_Tower_Top_Base_WIp']:
            p=c.get_world_location()
            out.append(dict(label=label,mesh=c.static_mesh.get_name(),position=[p.x,p.y,p.z]))
pathlib.Path(unreal.Paths.project_dir(),'Saved/tower_anchors.json').write_text(json.dumps(out,indent=2))
