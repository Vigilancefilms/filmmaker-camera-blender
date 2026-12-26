# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Adam Edward Brooks
bl_info={"name":"Filmmaker Camera","author":"Adam Edward Brooks","version":(1,2,1),"blender":(5,0,0),"location":"3D View > Sidebar (N) > FILMMAKER","description":"Fly the camera like a game, save shots, record a move, export for ComfyUI","category":"Camera"}
import bpy,math,time,os,re,shutil,tempfile,json
from mathutils import Vector as V,Euler,Matrix,Quaternion as Q
import numpy as np
from bpy.props import EnumProperty,BoolProperty,StringProperty,PointerProperty,FloatProperty,IntProperty

SPEED={'SLOW':.45,'NORMAL':1.2,'FAST':3.0}
LENSES=(28,50,85,135)
TEST={}            # only used by automated tests
STATE={'running':False,'msg':''}
CLEAN=('show_floor','show_axis_x','show_axis_y','show_axis_z','show_cursor','show_outline_selected','show_object_origins','show_text','show_bones','show_extras','show_motion_paths')

# ---------------------------------------------------------------- helpers
def people(scene):
    return sorted([o for o in scene.objects if o.type=='ARMATURE' and o.pose and any(b in o.pose.bones for b in('chest','head','mixamorig:Spine2','mixamorig1:Spine2'))],key=lambda o:o.name)
def nice(o): return re.sub(r'[_ ]?(rig|armature)$','',o.name,flags=re.I).replace('_',' ').title()
def target_pos(o,deps=None):
    e=o.evaluated_get(deps or bpy.context.evaluated_depsgraph_get())
    for b in('chest','mixamorig:Spine2','mixamorig1:Spine2','head'):
        if b in e.pose.bones: return e.matrix_world@((e.pose.bones[b].head+e.pose.bones[b].tail)/2 if b!='chest' else e.pose.bones[b].head)
    return e.matrix_world.translation.copy()
def yaw_pitch(fwd):
    f=fwd.normalized(); return math.atan2(-f.x,f.y),math.asin(max(-1,min(1,f.z)))
def rot(yaw,pitch,roll=0): return (Euler((math.pi/2+pitch,0,yaw),'XYZ').to_quaternion()@Q((0,0,1),roll))
def wrap(a): return (a+math.pi)%(2*math.pi)-math.pi
def view3d(ctx):
    wins=[ctx.window] if ctx.window else list(ctx.window_manager.windows)
    for w in wins:
        A=[a for a in w.screen.areas if a.type=='VIEW_3D']
        if ctx.area in A: A=[ctx.area]
        if A:
            a=max(A,key=lambda a:a.width*a.height); return w,a,next(r for r in a.regions if r.type=='WINDOW'),a.spaces.active
    return None,None,None,None
def look_through(ctx,cam):
    ctx.scene.camera=cam; w,a,r,s=view3d(ctx)
    if not a: return
    s.region_3d.view_perspective='CAMERA'; s.overlay.show_relationship_lines=False
    cam.data.passepartout_alpha=.92; cam.data.show_passepartout=True
    try:
        with ctx.temp_override(window=w,area=a,region=r,space_data=s): bpy.ops.view3d.view_center_camera()
    except Exception: pass
    a.tag_redraw()
def fly_cam(ctx):
    c=ctx.scene.objects.get('FlyCam')
    if not c:
        c=bpy.data.objects.new('FlyCam',bpy.data.cameras.new('FlyCam')); ctx.scene.collection.objects.link(c)
        c.data.sensor_width=36; c.data.lens=50; c.data.clip_start=.02; c['director']='FLY'
    c.animation_data_clear(); c.data.animation_data_clear(); c.rotation_mode='QUATERNION'; return c
def copy_view(src,dst):
    m=src.matrix_world.copy(); dst.location=m.translation; dst.rotation_quaternion=m.to_quaternion(); dst.data.lens=src.data.lens; dst.data.sensor_width=src.data.sensor_width; dst.data.sensor_fit=src.data.sensor_fit
def next_name(ctx,base):
    n=1
    while f'{base} {n:02d}' in bpy.data.objects: n+=1
    return f'{base} {n:02d}'
def new_cam(ctx,kind,src):
    c=bpy.data.objects.new(next_name(ctx,kind),bpy.data.cameras.new(kind)); ctx.scene.collection.objects.link(c); c.rotation_mode='QUATERNION'; c['director']=kind; c.data.clip_start=.02; copy_view(src,c); return c
def cams(scene,kind): return sorted([o for o in scene.objects if o.type=='CAMERA' and o.get('director')==kind],key=lambda o:o.name)

# ---------------------------------------------------------------- flying physics (kept separate so it can be tested)
class Pilot:
    def __init__(s,loc,quat,lens):
        s.p=V(loc); f=quat@V((0,0,-1)); s.yaw,s.pitch=yaw_pitch(f); s.ty,s.tp=s.yaw,s.pitch; s.v=V((0,0,0)); s.lens=lens; s.oy=s.op=0.0; s.e=None; s.tg=None; s.sy=s.sp=0.0
    def look(s,dx,dy,k):
        z=.0022*k*min(1,50/s.lens); s.ty-=dx*z; s.tp=max(-1.5,min(1.5,s.tp+dy*z)); s.oy-=dx*z; s.op+=dy*z
        s.oy=max(-.6,min(.6,s.oy)); s.op=max(-.6,min(.6,s.op))
    def step(s,dt,keys,speed,tgt=None):
        dt=min(dt,.1); mv=V((('D' in keys)-('A' in keys),('E' in keys)-('Q' in keys),('W' in keys)-('S' in keys)))
        if mv.length>1: mv.normalize()
        s.v+=(mv*speed-s.v)*(1-math.exp(-dt*5)); q=rot(s.yaw,s.pitch); f=q@V((0,0,-1)); r=q@V((1,0,0))
        if tgt is not None:
            s.tg=V(tgt) if s.tg is None else s.tg.lerp(tgt,1-math.exp(-dt*8)); tgt=s.tg
            d=s.p-tgt; h=V((d.x,d.y,0)); R=max(h.length,.35); a=s.v.x*dt/R; c,n=math.cos(a),math.sin(a)       # A / D circle around them
            h=V((h.x*c-h.y*n,h.x*n+h.y*c,0)); R2=max(.35,h.length-s.v.z*dt); h=h.normalized()*R2 if h.length>1e-4 else V((0,-R2,0))
            s.p=V((tgt.x+h.x,tgt.y+h.y,s.p.z+s.v.y*dt)); s.p.z=max(.06,s.p.z)
            y,p=yaw_pitch(tgt-s.p); g=1-math.exp(-dt*14); s.sy+=(s.oy-s.sy)*g; s.sp+=(s.op-s.sp)*g
            if s.e is None: s.e=[wrap(s.yaw-y),s.pitch-p]                    # ease onto them once, then stay locked
            z=math.exp(-dt*4); s.e=[s.e[0]*z,s.e[1]*z]; s.yaw=wrap(y+s.sy+s.e[0]); s.pitch=max(-1.5,min(1.5,p+s.sp+s.e[1])); s.ty,s.tp=s.yaw,s.pitch
            return s.p.copy(),rot(s.yaw,s.pitch)
        else:
            s.p+=r*s.v.x*dt+V((0,0,1))*s.v.y*dt+f*s.v.z*dt; s.p.z=max(.06,s.p.z); k=16
        e=1-math.exp(-dt*k); s.yaw+=wrap(s.ty-s.yaw)*e; s.pitch+=(s.tp-s.pitch)*e
        return s.p.copy(),rot(s.yaw,s.pitch)
def smooth(x,sig):
    if sig<=0 or len(x)<3: return x
    n=int(sig*3)+1; k=np.exp(-.5*(np.arange(-n,n+1)/sig)**2); k/=k.sum(); return np.stack([np.convolve(np.pad(c,(n,n),mode='edge'),k,'valid') for c in x.T],1)
def wobble(p,q,s):
    w=lambda a,h,o:a*math.sin(6.2832*h*s+o)
    return p+V((w(.008,.43,1)+w(.003,1.2,2),w(.008,.37,3)+w(.003,1.4,.5),w(.007,.5,2)+w(.003,1.7,1))),q@Euler((w(.005,.6,1)+w(.002,1.8,0),w(.006,.45,2),w(.010,.33,.4)+w(.003,1.1,2))).to_quaternion()
def bake_take(ctx,samples,feel,src):
    """samples: [(frame float, loc, quat, lens)] -> new animated camera"""
    sc=ctx.scene; fs,fe=sc.frame_start,sc.frame_end; t=np.array([s[0] for s in samples]); L=np.array([s[1][:] for s in samples]); ln=np.array([s[3] for s in samples]); qs=[samples[0][2].copy()]
    for s in samples[1:]:
        q=s[2].copy()
        if q.dot(qs[-1])<0: q.negate()
        qs.append(q)
    qa=np.array([q[:] for q in qs]); fr=np.arange(fs,fe+1); it=lambda a:np.stack([np.interp(fr,t,c) for c in a.T],1)
    P,R=it(L),it(qa); ln=np.interp(fr,t,ln); sg=9 if feel=='SMOOTH' else 3.5; P=smooth(P,sg); R=smooth(R,sg)
    c=new_cam(ctx,'Take',src); c['range']=[fs,fe]; pq=None
    for i,f in enumerate(fr):
        q=Q(R[i]).normalized(); p=V(P[i])
        if feel=='HANDHELD':
            p,q=wobble(p,q,(f-fs)/24)
        if pq and q.dot(pq)<0: q.negate()
        pq=q.copy(); c.location=p; c.rotation_quaternion=q; c.keyframe_insert('location',frame=int(f)); c.keyframe_insert('rotation_quaternion',frame=int(f))
        if ln.max()-ln.min()>.01: c.data.lens=float(ln[i]); c.data.keyframe_insert('lens',frame=int(f))
    return c

# ---------------------------------------------------------------- shot length (H3 wants 17n+5 frames, so lengths snap to the nearest one that fits)
def snap(n): return max(22,17*round((n-5)/17)+5)
def active_move(sc):
    c=sc.objects.get(sc.director.move); return c if c and c.get('director')=='Move' else None
def set_range(sc,a,b):
    sc.frame_start,sc.frame_end=1 if a<1 else a,b; c=sc.camera
    if sc.director.how=='KEYS': c=active_move(sc)                      # never trims a recorded take by accident
    elif not(c and c.get('director')=='Take'): c=None
    if c: c['range']=[sc.frame_start,sc.frame_end]
def get_len(s): sc=s.id_data; return (sc.frame_end-sc.frame_start+1)/sc.render.fps
def set_len(s,v): sc=s.id_data; set_range(sc,sc.frame_start,sc.frame_start+snap(v*sc.render.fps)-1)
def get_mom(s): sc=s.id_data; return max(0,min(100,100*(sc.frame_current-sc.frame_start)/max(1,sc.frame_end-sc.frame_start)))
def set_mom(s,v): sc=s.id_data; sc.frame_current=round(sc.frame_start+v/100*(sc.frame_end-sc.frame_start))
def whole(sc):
    e=[a.frame_range[1] for o in people(sc) if o.animation_data for a in [o.animation_data.action] if a]; e=int(max(e)) if e else 243; return max(22,17*((e-5)//17)+5)

# ---------------------------------------------------------------- keyframe moves
def ease(xk,yk,x):
    '''glides through every key, starts and ends gently, never overshoots'''
    xk,yk=np.asarray(xk,float),np.asarray(yk,float); n=len(xk); x=np.clip(x,xk[0],xk[-1])
    if n==1: return np.full(len(x),yk[0])
    h=np.diff(xk); d=np.diff(yk)/h; m=np.zeros(n)
    for i in range(1,n-1):
        if d[i-1]*d[i]>0: a,b=2*h[i]+h[i-1],h[i]+2*h[i-1]; m[i]=(a+b)/(a/d[i-1]+b/d[i])
    i=np.clip(np.searchsorted(xk,x,side='right')-1,0,n-2); u=(x-xk[i])/h[i]
    return yk[i]*(1+2*u)*(1-u)**2+h[i]*m[i]*u*(1-u)**2+yk[i+1]*u*u*(3-2*u)+h[i]*m[i+1]*u*u*(u-1)
def steady(xk,yk,x):
    '''one speed from key to key, corners slightly rounded'''
    y=np.interp(x,xk,yk)
    if len(x)<30: return y
    n=9; k=np.exp(-.5*(np.arange(-n,n+1)/3.0)**2); k/=k.sum(); return np.convolve(np.pad(y,n,mode='reflect',reflect_type='odd'),k,'valid')
def solve_move(keys,style,frames,tgt=None):
    '''keys: [{f,loc,quat,lens}], tgt: per-frame positions of the person being watched, or None. Returns [(loc,quat,lens)]'''
    keys=sorted(keys,key=lambda k:k['f']); fk=[k['f'] for k in keys]; rows=[]; fr=np.asarray(frames,float); fn=ease if style=='SMOOTH' else steady
    for k in keys:
        L=V(k['loc']); y,p=yaw_pitch(Q(k['quat'])@V((0,0,-1)))
        if tgt is not None:
            T=V(tgt[int(k['f']-frames[0])]); d=L-T; ty,tp=yaw_pitch(-d); rows.append([math.atan2(d.y,d.x),max(.05,d.xy.length),L.z,wrap(y-ty),p-tp,k['lens']])
        else: rows.append([L.x,L.y,L.z,y,p,k['lens']])
    A=np.array(rows); j=0 if tgt is not None else 3; A[:,j]=np.unwrap(A[:,j]); C=np.stack([fn(fk,A[:,i],fr) for i in range(6)],1); out=[]
    for i,c in enumerate(C):
        if tgt is not None:
            T=V(tgt[i]); P=V((T.x+c[1]*math.cos(c[0]),T.y+c[1]*math.sin(c[0]),c[2])); y,p=yaw_pitch(T-P); q=rot(y+c[3],p+c[4])
        else: P=V(c[:3]); q=rot(c[3],c[4])
        out.append((P,q,float(c[5])))
    return out
def get_keys(c): return json.loads(c.get('keys','[]'))
def bake_move(ctx,c,keys=None):
    sc=ctx.scene
    if keys is not None: c['keys']=json.dumps(sorted(keys,key=lambda k:k['f']))
    keys=get_keys(c); c.animation_data_clear(); c.data.animation_data_clear()
    if not keys: return
    a,b=min(sc.frame_start,keys[0]['f']),max(sc.frame_end,keys[-1]['f']); fr=list(range(a,b+1)); tg=None; who={k.get('lock','NONE') for k in keys}; o=sc.objects.get(next(iter(who))) if len(who)==1 else None
    if o and len(keys)>1:
        now=sc.frame_current; sm=sorted(set(list(range(a,b+1,4))+[b])); T=[]
        for f in sm: sc.frame_set(f); T.append(target_pos(o,ctx.evaluated_depsgraph_get())[:])
        sc.frame_set(now); T=np.array(T); tg=smooth(np.stack([np.interp(fr,sm,T[:,i]) for i in range(3)],1),5)
    S=solve_move(keys,c.get('style','SMOOTH'),fr,tg); act=bpy.data.actions.new(c.name); c.animation_data_create().action=act; pq=None; X=[]
    for f,(p,q,l) in zip(fr,S):
        if c.get('hand'): p,q=wobble(p,q,(f-a)/24)
        if pq and q.dot(pq)<0: q.negate()
        pq=q.copy(); X.append([*p,*q])
    X=np.array(X)
    for path,i0,n in(('location',0,3),('rotation_quaternion',3,4)):
        for i in range(n):
            fc=act.fcurve_ensure_for_datablock(c,path,index=i); fc.keyframe_points.add(len(fr)); fc.keyframe_points.foreach_set('co',np.stack([np.array(fr,float),X[:,i0+i]],1).ravel()); fc.keyframe_points.foreach_set('interpolation',np.ones(len(fr),int)); fc.update()
    ln=[s[2] for s in S]; c.data.lens=ln[0]
    if max(ln)-min(ln)>.01:
        for f,l in zip(fr,ln): c.data.lens=l; c.data.keyframe_insert('lens',frame=f)
    ctx.view_layer.update()

# ---------------------------------------------------------------- on-screen help
def hud(op):
    import blf,gpu
    from gpu_extras.batch import batch_for_shader
    r=bpy.context.region
    if not r or bpy.context.area!=op.area: return
    u=bpy.context.preferences.system.ui_scale; W,H=r.width,r.height
    def box(x,y,w,h,c):
        sh=gpu.shader.from_builtin('UNIFORM_COLOR'); b=batch_for_shader(sh,'TRI_FAN',{"pos":[(x,y),(x+w,y),(x+w,y+h),(x,y+h)]}); gpu.state.blend_set('ALPHA'); sh.uniform_float("color",c); b.draw(sh)
    def txt(s,x,y,z,c=(1,1,1,1),mid=False):
        blf.size(0,z*u); w,_=blf.dimensions(0,s); blf.position(0,x-w/2 if mid else x,y,0); blf.color(0,*c); blf.draw(0,s)
    box(0,0,W,64*u,(0,0,0,.65))
    txt("W A S D  move     Q / E  down / up     MOUSE  look     WHEEL  speed     1 2 3 4  lens     SPACE  play the action",W/2,38*u,14,(1,1,1,1),True)
    txt("LEFT CLICK = keep this      RIGHT CLICK = cancel" if op.mode=='FLY' else "LEFT CLICK = stop and keep what you filmed      RIGHT CLICK = cancel",W/2,14*u,15,(.45,1,.55,1),True)
    txt(f"{op.pilot.lens:.0f} mm     speed {op.mult:.1f}x"+(f"     locked on {op.lockname}" if op.lock else ""),20*u,78*u,16,(1,.9,.4,1))
    if op.mode=='REC':
        if op.count>0: txt(str(math.ceil(op.count)),W/2,H*.5,120,(1,.3,.3,1),True); txt("Get into position. Filming starts at zero.",W/2,H*.5-40*u,20,(1,1,1,1),True)
        else:
            box(20*u,104*u,150*u,34*u,(.8,0,0,.9)); sc=bpy.context.scene; txt(f"REC  {(op.fpos-sc.frame_start)/sc.render.fps:4.1f}s",30*u,113*u,18)
            box(0,64*u,W*(op.fpos-sc.frame_start)/max(1,sc.frame_end-sc.frame_start),5*u,(1,.15,.15,1))

# ---------------------------------------------------------------- FLY / RECORD
class DIRECTOR_OT_fly(bpy.types.Operator):
    bl_idname="director.fly"; bl_label="Fly"; bl_options={'UNDO'}; bl_description="Look through the camera and fly it like a game"
    mode: EnumProperty(items=[('FLY','Fly',''),('REC','Record','')])
    def invoke(s,ctx,ev):
        if STATE['running']: return {'CANCELLED'}
        w,a,r,sp=view3d(ctx)
        if not a: s.report({'ERROR'},'Open a 3D view first'); return {'CANCELLED'}
        s.win,s.area,s.region,s.space=w,a,r,sp; sc=ctx.scene; st=sc.director
        if ctx.screen.is_animation_playing: bpy.ops.screen.animation_cancel(restore_frame=False)
        old=sc.camera; rv=sp.region_3d; s.old=old.name if old else None; c=fly_cam(ctx)
        if old and old!=c: ctx.view_layer.update(); copy_view(old.evaluated_get(ctx.evaluated_depsgraph_get()),c)
        elif not old:
            m=rv.view_matrix.inverted(); c.location=m.translation; c.rotation_quaternion=m.to_quaternion()
        s.ov={k:getattr(sp.overlay,k) for k in CLEAN}
        for k in CLEAN: setattr(sp.overlay,k,False)
        s.cam=c; s.back=(c.location.copy(),c.rotation_quaternion.copy(),c.data.lens,sc.frame_current); s.pilot=Pilot(c.location,c.rotation_quaternion,c.data.lens); look_through(ctx,c)
        s.keys=set(); s.mult=1.0; s.play=False; s.samples=[]; s.fpos=float(sc.frame_current); s.count=3.0 if s.mode=='REC' else 0
        if s.mode=='REC': sc.frame_set(sc.frame_start); s.fpos=float(sc.frame_start)
        s.lock=sc.objects.get(st.lock) if st.lock!='NONE' else None; s.lockname=nice(s.lock) if s.lock else ''; s.t=time.perf_counter(); s.t0=s.t
        s.cx,s.cy=r.x+r.width//2,r.y+r.height//2; s.mx=s.my=None; s.warping=True
        if not TEST: w.cursor_modal_set('NONE'); w.cursor_warp(s.cx,s.cy)
        s.timer=ctx.window_manager.event_timer_add(1/60,window=w); s.h=bpy.types.SpaceView3D.draw_handler_add(hud,(s,),'WINDOW','POST_PIXEL'); ctx.window_manager.modal_handler_add(s); STATE['running']=True; return {'RUNNING_MODAL'}
    def end(s,ctx):
        ctx.window_manager.event_timer_remove(s.timer); bpy.types.SpaceView3D.draw_handler_remove(s.h,'WINDOW'); STATE['running']=False
        for k,v in s.ov.items(): setattr(s.space.overlay,k,v)
        if not TEST: s.win.cursor_modal_restore()
        for a in s.win.screen.areas: a.tag_redraw()
    def cancel(s,ctx): s.end(ctx)
    def modal(s,ctx,ev):
        try: return s._modal(ctx,ev)
        except Exception as e:
            s.end(ctx); STATE['msg']='ERR '+repr(e); s.report({'ERROR'},f'Fly stopped: {e}'); return {'CANCELLED'}
    def _modal(s,ctx,ev):
        sc=ctx.scene; k={'UP_ARROW':'W','DOWN_ARROW':'S','LEFT_ARROW':'A','RIGHT_ARROW':'D'}.get(ev.type,ev.type)
        if ev.type=='WINDOW_DEACTIVATE': s.keys.clear()
        if k in('W','A','S','D','Q','E'):
            (s.keys.add if ev.value=='PRESS' else s.keys.discard)(k) if ev.value in('PRESS','RELEASE') else None
        elif ev.type in('MOUSEMOVE','INBETWEEN_MOUSEMOVE') and not TEST:
            x,y=ev.mouse_x,ev.mouse_y; dc=abs(x-s.cx)+abs(y-s.cy)
            if s.mx is None or (s.warping and dc<abs(x-s.mx)+abs(y-s.my)): s.mx,s.my=x,y; s.warping=dc>200   # the cursor has just been put back in the middle
            else:
                s.pilot.look(x-s.mx,y-s.my,sc.director.mouse); s.mx,s.my=x,y
                if not s.warping and (abs(x-s.cx)>s.region.width*.25 or abs(y-s.cy)>s.region.height*.25): s.warping=True; s.win.cursor_warp(s.cx,s.cy)
        elif ev.type=='WHEELUPMOUSE': s.mult=min(6,s.mult*1.25)
        elif ev.type=='WHEELDOWNMOUSE': s.mult=max(.1,s.mult/1.25)
        elif ev.type in('ONE','TWO','THREE','FOUR','NUMPAD_1','NUMPAD_2','NUMPAD_3','NUMPAD_4') and ev.value=='PRESS': s.pilot.lens=float(LENSES[{'ONE':0,'TWO':1,'THREE':2,'FOUR':3}.get(ev.type,int(ev.type[-1])-1 if ev.type[-1].isdigit() else 0)])
        elif ev.type=='SPACE' and ev.value=='PRESS' and s.mode=='FLY': s.play=not s.play
        elif ev.type in('LEFTMOUSE','RET','NUMPAD_ENTER') and ev.value=='PRESS' and time.perf_counter()-s.t0>.35: return s.keep(ctx)
        elif ev.type in('RIGHTMOUSE','ESC') and ev.value=='PRESS': return s.drop(ctx)
        elif ev.type=='TIMER':
            now=time.perf_counter(); dt=now-s.t; s.t=now; keys=set(s.keys)
            if TEST: keys|=set(TEST.get('keys','')); 
            half=.5 if (s.mode=='REC' and sc.director.half) else 1.0
            if s.count>0:
                s.count-=dt
            elif s.mode=='REC' or s.play:
                s.fpos+=dt*sc.render.fps*half
                if s.fpos>=sc.frame_end:
                    if s.mode=='REC': s.fpos=sc.frame_end
                    else: s.fpos=sc.frame_start
                f=int(s.fpos)
                if f!=sc.frame_current: sc.frame_set(f)
            tg=target_pos(s.lock,ctx.evaluated_depsgraph_get()) if s.lock else None
            p,q=s.pilot.step(dt,keys,SPEED[sc.director.speed]*s.mult*(2 if ev.shift else 1),tg); s.cam.location=p; s.cam.rotation_quaternion=q; s.cam.data.lens=s.pilot.lens
            if s.mode=='REC' and s.count<=0:
                s.samples.append((s.fpos,p,q.copy(),s.pilot.lens))
                if s.fpos>=sc.frame_end: return s.keep(ctx)
            s.area.tag_redraw()
            if TEST and now-s.t0>TEST.get('sec',2): return s.keep(ctx)
        return {'RUNNING_MODAL'}
    def keep(s,ctx):
        s.end(ctx)
        if s.mode=='REC':
            if len(s.samples)<5: s.report({'WARNING'},'Stopped before filming started. Nothing saved.'); return {'FINISHED'}
            c=bake_take(ctx,s.samples,ctx.scene.director.feel,s.cam); ctx.scene.frame_set(ctx.scene.frame_start); look_through(ctx,c); s.report({'INFO'},f'{c.name} saved. Press PLAY to watch it.')
        return {'FINISHED'}
    def drop(s,ctx):
        l,q,n,f=s.back; s.cam.location=l; s.cam.rotation_quaternion=q; s.cam.data.lens=n; s.end(ctx); ctx.scene.frame_set(f)
        o=bpy.data.objects.get(s.old) if s.old else None
        if o: look_through(ctx,o)
        return {'CANCELLED'}

class DIRECTOR_OT_lens(bpy.types.Operator):
    bl_idname="director.lens"; bl_label="Lens"; bl_options={'UNDO'}; bl_description="Change the lens. On a keyframe it changes that keyframe, so the shot can zoom"; mm: FloatProperty()
    def execute(s,ctx):
        c=ctx.scene.camera
        if c and c.get('director')=='Move':
            K=get_keys(c); here=[k for k in K if k['f']==ctx.scene.frame_current]
            for k in here or K: k['lens']=s.mm
            bake_move(ctx,c,K); s.report({'INFO'},f'{s.mm:.0f}mm on this keyframe' if here else f'{s.mm:.0f}mm on the whole move')
        elif c and c.get('director')=='Take': c.data.animation_data_clear(); c.data.lens=s.mm
        elif c: c.data.lens=s.mm
        return {'FINISHED'}
class DIRECTOR_OT_lock(bpy.types.Operator):
    bl_idname="director.lock"; bl_label="Keep looking at"; bl_description="The camera stays pointed at this person, and A and D circle around them"; name: StringProperty()
    def execute(s,ctx): ctx.scene.director.lock=s.name; return {'FINISHED'}
class DIRECTOR_OT_lost(bpy.types.Operator):
    bl_idname="director.lost"; bl_label="I'm lost, take me back"; bl_description="Put the camera back in front of the people"
    def execute(s,ctx):
        P=people(ctx.scene); dg=ctx.evaluated_depsgraph_get(); t=sum((target_pos(o,dg) for o in P),V((0,0,0)))/len(P) if P else V((0,0,1)); c=fly_cam(ctx); c.data.lens=50; c.data.sensor_fit='AUTO'
        f=V((0,-1,0))
        if P:
            L=ctx.scene.objects.get(ctx.scene.director.lock) or max(P,key=lambda o:target_pos(o,dg).z); e=L.evaluated_get(dg)
            if 'lShldr' in e.pose.bones: a=e.matrix_world.to_3x3()@(e.pose.bones['lShldr'].head-e.pose.bones['rShldr'].head); f=a.cross(V((0,0,1))); f.z=0; f=f.normalized()*(1 if f.length else 0)
        c.location=t+f*3.0+V((0,0,.35)); y,p=yaw_pitch(t-c.location); c.rotation_quaternion=rot(y,p); look_through(ctx,c); return {'FINISHED'}
class DIRECTOR_OT_save(bpy.types.Operator):
    bl_idname="director.save"; bl_label="SAVE THIS SHOT"; bl_description="Keep this exact angle in the list"
    def execute(s,ctx):
        c=ctx.scene.camera
        if not c: return {'CANCELLED'}
        n=new_cam(ctx,'Shot',c.evaluated_get(ctx.evaluated_depsgraph_get())); n['frame']=ctx.scene.frame_current; s.report({'INFO'},n.name+' saved'); return {'FINISHED'}
class DIRECTOR_OT_goto(bpy.types.Operator):
    bl_idname="director.goto"; bl_label="Look through this"; name: StringProperty()
    def execute(s,ctx):
        c=bpy.data.objects.get(s.name)
        if c:
            if 'range' in c: ctx.scene.frame_start,ctx.scene.frame_end=c['range'][0],c['range'][1]
            if c.get('director')=='Move': ctx.scene.director.move=c.name
            if 'frame' in c: ctx.scene.frame_set(int(c['frame']))
            elif c.get('director') in('Take','Move'): ctx.scene.frame_set(ctx.scene.frame_start)
            look_through(ctx,c)
        return {'FINISHED'}
class DIRECTOR_OT_remove(bpy.types.Operator):
    bl_idname="director.remove"; bl_label="Remove from the list"; bl_options={'UNDO'}; name: StringProperty()
    def execute(s,ctx):
        c=bpy.data.objects.get(s.name)
        if c and c.get('director') in('Shot','Take','Move'):
            if ctx.scene.camera==c: look_through(ctx,fly_cam(ctx))
            bpy.data.objects.remove(c)
        return {'FINISHED'}
class DIRECTOR_OT_key(bpy.types.Operator):
    bl_idname="director.key"; bl_label="ADD KEYFRAME"; bl_options={'UNDO'}; bl_description="The camera will be exactly here at this moment. Do it again at another moment and it moves between them"
    def execute(s,ctx):
        sc=ctx.scene; st=sc.director; src=sc.camera
        if not src: return {'CANCELLED'}
        ctx.view_layer.update(); e=src.evaluated_get(ctx.evaluated_depsgraph_get()); m=e.matrix_world.copy(); lens=e.data.lens; c=active_move(sc)
        if not c: c=new_cam(ctx,'Move',e); st.move=c.name; c['range']=[sc.frame_start,sc.frame_end]; c['style']='SMOOTH'; c['hand']=0; c['keys']='[]'
        K=[k for k in get_keys(c) if k['f']!=sc.frame_current]; K.append(dict(f=sc.frame_current,loc=list(m.translation),quat=list(m.to_quaternion()),lens=lens,lock=st.lock if st.lock in sc.objects else 'NONE'))
        bake_move(ctx,c,K); look_through(ctx,c); n=len(K); s.report({'INFO'},'First keyframe set. Now go to a later moment, FLY, and add another.' if n==1 else f'{n} keyframes. Press PLAY to watch.'); return {'FINISHED'}
class DIRECTOR_OT_keyedit(bpy.types.Operator):
    bl_idname="director.keyedit"; bl_label="Keyframe"; bl_options={'UNDO'}; do: StringProperty(); f: IntProperty()
    @classmethod
    def description(cls,ctx,p): return {'GO':'Jump to this keyframe','EARLY':'Move it earlier','LATE':'Move it later','DEL':'Delete this keyframe'}.get(p.do,'')
    def execute(s,ctx):
        sc=ctx.scene; c=active_move(sc)
        if not c: return {'CANCELLED'}
        K=get_keys(c); i=next((i for i,k in enumerate(K) if k['f']==s.f),None)
        if i is None: return {'CANCELLED'}
        if s.do=='DEL':
            K.pop(i)
            if not K:
                look=sc.camera==c; fc=fly_cam(ctx); copy_view(c.evaluated_get(ctx.evaluated_depsgraph_get()),fc); bpy.data.objects.remove(c); sc.director.move=''
                if look: look_through(ctx,fc)
                return {'FINISHED'}
            bake_move(ctx,c,K)
        elif s.do in('EARLY','LATE'):
            g=max(1,round(sc.render.fps*.25)); f=s.f+(g if s.do=='LATE' else -g); lo=K[i-1]['f']+2 if i else sc.frame_start; hi=K[i+1]['f']-2 if i<len(K)-1 else sc.frame_end; f=max(lo,min(hi,f)) if lo<=hi else s.f; K[i]['f']=f; bake_move(ctx,c,K); sc.frame_set(f)
        else: sc.frame_set(s.f)
        look_through(ctx,c); return {'FINISHED'}
class DIRECTOR_OT_moveset(bpy.types.Operator):
    bl_idname="director.moveset"; bl_label="Move"; bl_options={'UNDO'}; do: StringProperty()
    @classmethod
    def description(cls,ctx,p): return {'NEW':'Leave this move in the list and start another','SMOOTH':'Starts and stops gently','STEADY':'One speed from keyframe to keyframe','HAND':'Adds a little hand shake','FIT':'Spread the keyframes so the move fills the whole shot'}.get(p.do,'')
    def execute(s,ctx):
        sc=ctx.scene; st=sc.director; c=active_move(sc)
        if s.do=='NEW': st.move=''; return {'FINISHED'}
        if not c: return {'CANCELLED'}
        K=get_keys(c)
        if s.do in('SMOOTH','STEADY'): c['style']=s.do
        elif s.do=='HAND': c['hand']=0 if c.get('hand') else 1
        elif s.do=='FIT' and len(K)>1:
            a,b=K[0]['f'],K[-1]['f']
            for k in K: k['f']=round(sc.frame_start+(k['f']-a)/(b-a)*(sc.frame_end-sc.frame_start))
        bake_move(ctx,c,K); look_through(ctx,c); return {'FINISHED'}
class DIRECTOR_OT_length(bpy.types.Operator):
    bl_idname="director.length"; bl_label="Shot length"; bl_options={'UNDO'}; sec: FloatProperty(); do: StringProperty()
    @classmethod
    def description(cls,ctx,p): return {'START':'The shot begins at the moment you are looking at now','END':'The shot ends at the moment you are looking at now','ALL':'Back to the whole scene'}.get(p.do,'Set the shot length')
    def execute(s,ctx):
        sc=ctx.scene; n=sc.frame_end-sc.frame_start+1; f=sc.frame_current
        if s.do=='START': set_range(sc,f,f+n-1)
        elif s.do=='END':
            if f<=sc.frame_start: s.report({'WARNING'},'Go to a later moment first'); return {'CANCELLED'}
            set_range(sc,sc.frame_start,sc.frame_start+snap(f-sc.frame_start+1)-1)
        elif s.do=='ALL': set_range(sc,1,whole(sc))
        else: set_range(sc,sc.frame_start,sc.frame_start+snap(s.sec*sc.render.fps)-1)
        if not sc.frame_start<=sc.frame_current<=sc.frame_end: sc.frame_set(sc.frame_start)
        return {'FINISHED'}
class DIRECTOR_OT_play(bpy.types.Operator):
    bl_idname="director.play"; bl_label="PLAY"; bl_description="Play or stop"
    def execute(s,ctx):
        w,a,r,sp=view3d(ctx)
        if not ctx.screen.is_animation_playing: ctx.scene.frame_set(ctx.scene.frame_start)
        with ctx.temp_override(window=w,area=a,region=r): bpy.ops.screen.animation_play()
        return {'FINISHED'}
class DIRECTOR_OT_shape(bpy.types.Operator):
    bl_idname="director.shape"; bl_label="Shape"; w: bpy.props.IntProperty(); h: bpy.props.IntProperty()
    def execute(s,ctx):
        r=ctx.scene.render; r.resolution_x,r.resolution_y,r.resolution_percentage=s.w,s.h,100
        if ctx.scene.camera: look_through(ctx,ctx.scene.camera)
        return {'FINISHED'}

# ---------------------------------------------------------------- EXPORT
def outline(rgb):
    g=(rgb[...,:3].astype(np.float32)@np.array([.299,.587,.114],np.float32)); p=np.pad(g,1,mode='edge'); b=(p[:-2]+2*p[1:-1]+p[2:])/4; b=(b[:,:-2]+2*b[:,1:-1]+b[:,2:])/4; p=np.pad(b,1,mode='edge')
    gx=(p[:-2,2:]+2*p[1:-1,2:]+p[2:,2:])-(p[:-2,:-2]+2*p[1:-1,:-2]+p[2:,:-2]); gy=(p[2:,:-2]+2*p[2:,1:-1]+p[2:,2:])-(p[:-2,:-2]+2*p[:-2,1:-1]+p[:-2,2:]); m=np.abs(gx)+np.abs(gy); q=np.pad(m,1); c=q[1:-1,1:-1]
    a=(np.degrees(np.arctan2(gy,gx))+180)%180; S=lambda dy,dx:q[1+dy:q.shape[0]-1+dy,1+dx:q.shape[1]-1+dx]
    z0=(a<22.5)|(a>=157.5); z1=(a>=22.5)&(a<67.5); z2=(a>=67.5)&(a<112.5); z3=~(z0|z1|z2)
    k=(z0&(c>S(0,-1))&(c>=S(0,1)))|(z1&(c>S(-1,-1))&(c>=S(1,1)))|(z2&(c>S(-1,0))&(c>=S(1,0)))|(z3&(c>S(-1,1))&(c>=S(1,-1)))
    return ((k&(m>45))*255).astype(np.uint8)
def set_out(sc,video,path):
    im=sc.render.image_settings
    if video:
        im.media_type='VIDEO'; im.file_format='FFMPEG'; f=sc.render.ffmpeg; f.format='MPEG4'; f.codec='H264'; f.constant_rate_factor='HIGH' if video==1 else 'PERC_LOSSLESS'; f.audio_codec='NONE'
    else: im.media_type='IMAGE'; im.file_format='PNG'; im.color_mode='RGB'; im.compression=15
    sc.render.filepath=path
ENC = """
import bpy,sys,json,os
for J in json.loads(open(sys.argv[-1],encoding='utf-8').read()):
    sc=bpy.context.scene; r=sc.render; r.resolution_x,r.resolution_y,r.resolution_percentage=J['w'],J['h'],100; r.fps=J['fps']; r.fps_base=1; sc.frame_start=1; sc.frame_end=len(J['names']); sc.view_settings.view_transform='Standard'
    sc.sequence_editor_clear(); se=sc.sequence_editor_create(); col=se.strips if hasattr(se,'strips') else se.sequences; st=col.new_image('s',os.path.join(J['folder'],J['names'][0]),1,1)
    for n in J['names'][1:]: st.elements.append(n)
    try: st.frame_final_duration=len(J['names'])
    except Exception: st.right_handle=len(J['names'])+1
    r.use_sequencer=True; im=r.image_settings; im.media_type='VIDEO'; im.file_format='FFMPEG'; f=r.ffmpeg; f.format='MPEG4'; f.codec='H264'; f.constant_rate_factor='PERC_LOSSLESS'; f.audio_codec='NONE'; r.use_file_extension=False; r.filepath=J['out']; bpy.ops.render.render(animation=True)
"""
def start_encode(folder,jobs):
    """joins the frames in a second, hidden Blender, so the open scene is never touched"""
    import subprocess
    a,b=os.path.join(folder,'enc.py'),os.path.join(folder,'enc.json'); open(a,'w',encoding='utf-8').write(ENC); open(b,'w',encoding='utf-8').write(json.dumps(jobs))
    return subprocess.Popen([bpy.app.binary_path,'--background','--factory-startup','--python-exit-code','1','--python',a,'--',b],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
class DIRECTOR_OT_export(bpy.types.Operator):
    bl_idname="director.export"; bl_label="MAKE COMFY FILES"; bl_description="Makes the outline video and first frame for ComfyUI, plus a grey preview"
    def invoke(s,ctx,ev):
        sc=ctx.scene; st=sc.director
        if STATE['running'] or not sc.camera: return {'CANCELLED'}
        s.inp=comfy_dir()
        if not s.inp: bpy.ops.director.folder('INVOKE_DEFAULT'); return {'CANCELLED'}
        if ctx.screen.is_animation_playing: bpy.ops.screen.animation_cancel(restore_frame=False)
        base=re.sub(r'[^A-Za-z0-9]+','_',(st.name.strip() or 'Fly')+'_'+sc.camera.name).strip('_'); n=base; i=2
        while os.path.exists(os.path.join(s.inp,n+'_OUTLINES.mp4')): n=f'{base}_v{i}'; i+=1
        s.n=n; d=os.path.dirname(bpy.data.filepath) if bpy.data.filepath else s.inp; s.prev=os.path.dirname(d) if os.path.basename(d).lower()=='blender' else d; s.tmp=tempfile.mkdtemp(prefix='_director_temp_',dir=s.prev); s.f=sc.frame_start; s.names=[]; s.proc=None; r=sc.render; sh=sc.display.shading
        s.keep=dict(engine=r.engine,pct=r.resolution_percentage,path=r.filepath,frame=sc.frame_current,ext=r.use_file_extension,view=sc.view_settings.view_transform,light=sh.light,ct=sh.color_type,sd=sh.show_shadows,cv=sh.show_cavity,disp=ctx.preferences.view.render_display_type,cols={o.name:tuple(o.color) for o in sc.objects if o.type=='MESH'},seq=r.use_sequencer)
        ctx.preferences.view.render_display_type='NONE'; r.engine='BLENDER_WORKBENCH'; r.resolution_percentage=100; sc.view_settings.view_transform='Standard'; r.use_sequencer=False; r.use_file_extension=True
        P=people(sc); shade=[.95,.60,.78,.45]; dg=ctx.evaluated_depsgraph_get()
        for o in sc.objects:
            if o.type!='MESH': continue
            who=next((p for p in P if o.parent==p or any(m.type=='ARMATURE' and m.object==p for m in o.modifiers)),None); hair=next((p for p in P for c in o.constraints if getattr(c,'target',None)==p),None)
            if who: k=shade[P.index(who)%4]
            elif hair: k=.42
            else:
                mt=next((m for m in o.data.materials if m),None); k=.02+.34*(sum(mt.diffuse_color[:3])/3 if mt else .4)
            o.color=(k,k,k,1)
        s.stage=0; s.win=ctx.window or ctx.window_manager.windows[0]; ctx.window_manager.progress_begin(0,100); s.timer=ctx.window_manager.event_timer_add(.01,window=s.win); ctx.window_manager.modal_handler_add(s); STATE['running']=True; STATE['msg']='Working... 0%'; return {'RUNNING_MODAL'}
    def look(s,sc,flat):
        sh=sc.display.shading
        if flat: sh.light='FLAT'; sh.color_type='OBJECT'; sh.show_shadows=False; sh.show_cavity=False
        else: sh.light='STUDIO'; sh.color_type='MATERIAL'; sh.show_shadows=True; sh.show_cavity=True
    def restore(s,ctx):
        sc=ctx.scene; k=s.keep; r=sc.render; sh=sc.display.shading; set_out(sc,0,k['path']); r.engine=k['engine']; r.resolution_percentage=k['pct']; r.use_file_extension=k['ext']; sc.view_settings.view_transform=k['view']; sh.light=k['light']; sh.color_type=k['ct']; sh.show_shadows=k['sd']; sh.show_cavity=k['cv']; r.use_sequencer=k['seq']; ctx.preferences.view.render_display_type=k['disp']
        for n,c in k['cols'].items():
            if n in sc.objects: sc.objects[n].color=c
        sc.frame_set(k['frame']); ctx.window_manager.progress_end(); ctx.window_manager.event_timer_remove(s.timer); shutil.rmtree(s.tmp,ignore_errors=True); STATE['running']=False
        for a in s.win.screen.areas: a.tag_redraw()
    def modal(s,ctx,ev):
        if ev.type=='ESC':
            if s.proc and s.proc.poll() is None: s.proc.kill(); s.proc.wait()
            s.restore(ctx); STATE['msg']='Stopped.'; return {'CANCELLED'}
        if ev.type!='TIMER': return {'RUNNING_MODAL'}
        try: return s.work(ctx)
        except Exception as e:
            import traceback; traceback.print_exc(); s.restore(ctx); STATE['msg']='ERR '+repr(e); s.report({'ERROR'},str(e)); return {'CANCELLED'}
    def work(s,ctx):
        import OpenImageIO as oiio
        sc=ctx.scene; r=sc.render; tot=sc.frame_end-sc.frame_start+1
        if s.stage==0:
            sc.frame_set(sc.frame_start); s.look(sc,False); r.resolution_percentage=200; set_out(sc,0,os.path.join(s.inp,s.n+'_FRAME1.png')); bpy.ops.render.render(write_still=True); r.resolution_percentage=100; s.stage=1; return {'RUNNING_MODAL'}
        if s.stage==1:
            t=time.perf_counter()
            while s.f<=sc.frame_end and time.perf_counter()-t<.25:
                i=s.f-sc.frame_start+1; sc.frame_set(s.f); a=os.path.join(s.tmp,f'g_{i:05d}.png'); b=os.path.join(s.tmp,f'f_{i:05d}.png'); o=os.path.join(s.tmp,f'o_{i:05d}.png')
                s.look(sc,False); set_out(sc,0,a); bpy.ops.render.render(write_still=True); s.look(sc,True); set_out(sc,0,b); bpy.ops.render.render(write_still=True)
                e=outline(oiio.ImageBuf(b).get_pixels(oiio.UINT8)); im=oiio.ImageBuf(oiio.ImageSpec(e.shape[1],e.shape[0],3,oiio.UINT8)); im.set_pixels(oiio.ROI(),np.repeat(e[...,None],3,2)); im.write(o); s.names.append(f'{i:05d}.png'); s.f+=1
            d=int(94*(s.f-sc.frame_start)/tot); ctx.window_manager.progress_update(d); STATE['msg']=f'Working... {d}%   (Esc stops it)'
            for ar in s.win.screen.areas: ar.tag_redraw()
            if s.f>sc.frame_end: s.stage=2
            return {'RUNNING_MODAL'}
        if s.stage==2:
            w,h=r.resolution_x,r.resolution_y; s.outs=[os.path.join(s.inp,s.n+'_OUTLINES.mp4'),os.path.join(s.prev,s.n+'_grey_preview.mp4')]
            s.proc=start_encode(s.tmp,[dict(folder=s.tmp,names=[k+n for n in s.names],out=o,w=w,h=h,fps=r.fps) for k,o in zip(('o_','g_'),s.outs)]); s.stage=3; s.t1=time.perf_counter(); STATE['msg']='Working... 95%   (Esc stops it)'; return {'RUNNING_MODAL'}
        if s.proc.poll() is None:
            if time.perf_counter()-s.t1>300: s.proc.kill(); raise RuntimeError('Joining the frames took too long')
            return {'RUNNING_MODAL'}
        if s.proc.returncode or not all(os.path.exists(o) for o in s.outs): raise RuntimeError('Could not join the frames into a video')
        s.restore(ctx); STATE['msg']=f'Done: {s.n} ({tot} frames)'; s.report({'INFO'},f'Done. In ComfyUI press R, then pick {s.n}_FRAME1.png and {s.n}_OUTLINES.mp4'); return {'FINISHED'}

# ---------------------------------------------------------------- PANEL
class DirectorPrefs(bpy.types.AddonPreferences):
    bl_idname=__name__
    comfy: StringProperty(name='ComfyUI input folder',description="The 'input' folder inside ComfyUI. The outline video and first frame are saved there",subtype='DIR_PATH',default='')
    def draw(s,ctx): s.layout.prop(s,'comfy')
def prefs():
    a=bpy.context.preferences.addons.get(__name__); return a.preferences if a else None
def comfy_dir():
    p=prefs(); d=bpy.path.abspath(p.comfy) if p and p.comfy else ''; return d if d and os.path.isdir(d) else ''
class DIRECTOR_OT_folder(bpy.types.Operator):
    bl_idname="director.folder"; bl_label="Use this folder"; bl_description="Choose the 'input' folder inside ComfyUI. You only do this once"
    directory: StringProperty(subtype='DIR_PATH'); filter_folder: BoolProperty(default=True,options={'HIDDEN'})
    def invoke(s,ctx,ev): s.directory=comfy_dir() or os.path.expanduser('~'); ctx.window_manager.fileselect_add(s); return {'RUNNING_MODAL'}
    def execute(s,ctx):
        d=bpy.path.abspath(s.directory)
        if os.path.basename(os.path.normpath(d)).lower()!='input':                       # picked the ComfyUI folder itself: step into input
            for k in(os.path.join(d,'input'),os.path.join(d,'ComfyUI','input')):
                if os.path.isdir(k): d=k; break
        if not os.path.isdir(d): s.report({'ERROR'},'That folder does not exist'); return {'CANCELLED'}
        prefs().comfy=d; bpy.ops.wm.save_userpref(); s.report({'INFO'},'ComfyUI folder set: '+d); return {'FINISHED'}
class DirectorSettings(bpy.types.PropertyGroup):
    speed: EnumProperty(name='Speed',items=[('SLOW','Slow',''),('NORMAL','Normal',''),('FAST','Fast','')],default='NORMAL')
    lock: StringProperty(default='NONE')
    feel: EnumProperty(name='Feel',items=[('SMOOTH','Smooth','Like a dolly or Steadicam'),('HANDHELD','Handheld','Like a phone in your hand')],default='SMOOTH')
    mouse: FloatProperty(name='Mouse sensitivity',default=1.0,min=.2,max=3,soft_max=3)
    move: StringProperty(default='')
    how: EnumProperty(name='Kind of move',items=[('KEYS','Keyframes','Set framings, and the camera moves between them'),('REC','Record','Fly it live and keep your move')],default='KEYS')
    length: FloatProperty(name='Seconds',description='How long the shot is. It snaps to the nearest length the video model accepts',min=.9,max=120,soft_max=20,precision=1,step=70,get=get_len,set=set_len)
    moment: FloatProperty(name='Moment',description='Drag to go through the shot',min=0,max=100,precision=0,subtype='PERCENTAGE',get=get_mom,set=set_mom)
    half: BoolProperty(name='Film in half speed (easier)',description='The action plays at half speed while you film. The finished take plays at normal speed',default=True)
    name: StringProperty(name='Name',default='MMA')
class Base:
    bl_space_type='VIEW_3D'; bl_region_type='UI'; bl_category='FILMMAKER'
    def line(s,b,x,c):
        r=b.row(align=True); n=f'{x.name}   {x.data.lens:.0f}mm'
        if 'range' in x: n+=f"   {(x['range'][1]-x['range'][0]+1)/bpy.context.scene.render.fps:.1f}s"
        r.operator('director.goto',text=n,depress=x==c).name=x.name; r.operator('director.remove',text='',icon='X').name=x.name
class DIRECTOR_PT_main(Base,bpy.types.Panel):
    bl_label="1. FLY"; bl_idname="DIRECTOR_PT_main"; bl_order=0
    def draw(s,ctx):
        b=s.layout; sc=ctx.scene; st=sc.director; c=sc.camera
        if STATE['running']: b.label(text=STATE['msg'] or 'Flying...',icon='REC')
        b.enabled=not STATE['running']
        r=b.row(); r.scale_y=2.0; r.operator('director.fly',text='FLY THE CAMERA',icon='VIEW_CAMERA').mode='FLY'
        b.row().prop(st,'speed',expand=True); b.prop(st,'mouse',slider=True); b.label(text='Keep looking at:')
        q=b.row(align=True); q.operator('director.lock',text='Nobody',depress=st.lock not in sc.objects).name='NONE'
        for o in people(sc): q.operator('director.lock',text=nice(o),depress=st.lock==o.name).name=o.name
        r=b.row(align=True)
        for m in LENSES: r.operator('director.lens',text=f'{m}mm',depress=bool(c and abs(c.data.lens-m)<.5)).mm=m
        r=b.row(align=True); R=sc.render; o=r.operator('director.shape',text='Phone 9:16',depress=R.resolution_x<R.resolution_y); o.w,o.h=576,1024; o=r.operator('director.shape',text='Film 16:9',depress=R.resolution_x>R.resolution_y); o.w,o.h=1024,576
        r=b.row(align=True); r.operator('director.lost',text="I'm lost",icon='LOOP_BACK'); r.operator('director.save',text='SAVE SHOT',icon='BOOKMARKS')
        for x in cams(sc,'Shot'): s.line(b,x,c)
class DIRECTOR_PT_length(Base,bpy.types.Panel):
    bl_label="2. SHOT LENGTH"; bl_idname="DIRECTOR_PT_length"; bl_order=1
    def draw(s,ctx):
        b=s.layout; sc=ctx.scene; st=sc.director; b.enabled=not STATE['running']; n=sc.frame_end-sc.frame_start+1
        b.prop(st,'length'); r=b.row(align=True)
        for x in(3,5,8,10,15): r.operator('director.length',text=f'{x}s',depress=snap(x*sc.render.fps)==n).sec=x
        r=b.row(align=True); r.operator('director.length',text='Start here').do='START'; r.operator('director.length',text='End here').do='END'; r.operator('director.length',text='All').do='ALL'
        if n>260: b.label(text='Over 10.8s is untested in Comfy',icon='INFO')
class DIRECTOR_PT_move(Base,bpy.types.Panel):
    bl_label="3. CAMERA MOVE"; bl_idname="DIRECTOR_PT_move"; bl_order=2
    def draw(s,ctx):
        b=s.layout; sc=ctx.scene; st=sc.director; c=sc.camera; b.enabled=not STATE['running']; fps=sc.render.fps; T=lambda f:(f-sc.frame_start)/fps
        b.row().prop(st,'how',expand=True); b.prop(st,'moment',text=f'Moment:  {T(sc.frame_current):.1f}s',slider=True)
        r=b.row(); r.scale_y=1.3; pl=ctx.screen.is_animation_playing; r.operator('director.play',text='STOP' if pl else 'PLAY',icon='PAUSE' if pl else 'PLAY')
        if st.how=='KEYS':
            m=active_move(sc); K=get_keys(m) if m else []; here=any(k['f']==sc.frame_current for k in K); r=b.row(); r.scale_y=1.8; r.operator('director.key',text='UPDATE KEYFRAME' if here else 'ADD KEYFRAME',icon='KEYFRAME_HLT' if here else 'KEY_HLT')
            if not K: b.label(text='Pick a moment, FLY, then add.')
            q=b.column(align=True)
            for k in K:
                r=q.row(align=True); o=r.operator('director.keyedit',text=f"{T(k['f']):.1f}s   {k['lens']:.0f}mm",depress=k['f']==sc.frame_current); o.do,o.f='GO',k['f']
                for d,ic in(('EARLY','TRIA_LEFT'),('LATE','TRIA_RIGHT'),('DEL','X')): o=r.operator('director.keyedit',text='',icon=ic); o.do,o.f=d,k['f']
            if m:
                r=b.row(align=True); S=m.get('style','SMOOTH')
                for d in('SMOOTH','STEADY'): r.operator('director.moveset',text=d.title(),depress=S==d).do=d
                r.operator('director.moveset',text='Handheld',depress=bool(m.get('hand'))).do='HAND'
                r=b.row(align=True); r.operator('director.moveset',text='Fit to shot').do='FIT'; r.operator('director.moveset',text='New move').do='NEW'
            for x in cams(sc,'Move'): s.line(b,x,c)
        else:
            r=b.row(); r.scale_y=1.8; r.alert=True; r.operator('director.fly',text='RECORD MY MOVE',icon='REC').mode='REC'
            b.prop(st,'half'); b.row().prop(st,'feel',expand=True)
            for x in cams(sc,'Take'): s.line(b,x,c)
class DIRECTOR_PT_comfy(Base,bpy.types.Panel):
    bl_label="4. SEND TO COMFY"; bl_idname="DIRECTOR_PT_comfy"; bl_order=3
    def draw(s,ctx):
        b=s.layout; sc=ctx.scene; st=sc.director; b.enabled=not STATE['running']; d=comfy_dir()
        if not d:
            b.label(text='Where is your ComfyUI input folder?',icon='QUESTION'); r=b.row(); r.scale_y=1.6; r.operator('director.folder',text='CHOOSE FOLDER',icon='FILE_FOLDER'); return
        b.prop(st,'name'); r=b.row(); r.scale_y=1.6; r.operator('director.export',icon='EXPORT')
        if sc.camera: b.label(text=f'Uses: {sc.camera.name}, {sc.frame_end-sc.frame_start+1} frames')
        if STATE['msg'] and not STATE['running']: b.label(text=STATE['msg'],icon='CHECKMARK' if STATE['msg'].startswith('Done') else 'INFO')
        b.operator('director.folder',text='Folder: '+os.path.join(os.path.basename(os.path.dirname(os.path.normpath(d))),os.path.basename(os.path.normpath(d))),icon='FILE_FOLDER')
def header(self,ctx):
    if not STATE['running']: self.layout.operator('director.fly',text='FLY',icon='VIEW_CAMERA').mode='FLY'
CL=(DirectorPrefs,DirectorSettings,DIRECTOR_OT_folder,DIRECTOR_OT_fly,DIRECTOR_OT_lens,DIRECTOR_OT_lock,DIRECTOR_OT_lost,DIRECTOR_OT_save,DIRECTOR_OT_goto,DIRECTOR_OT_remove,DIRECTOR_OT_play,DIRECTOR_OT_shape,DIRECTOR_OT_export,DIRECTOR_OT_key,DIRECTOR_OT_keyedit,DIRECTOR_OT_moveset,DIRECTOR_OT_length,DIRECTOR_PT_main,DIRECTOR_PT_length,DIRECTOR_PT_move,DIRECTOR_PT_comfy)
def register():
    STATE['running']=False; STATE['msg']=''
    for c in CL: bpy.utils.register_class(c)
    bpy.types.Scene.director=PointerProperty(type=DirectorSettings); bpy.types.VIEW3D_HT_header.append(header)
def unregister():
    bpy.types.VIEW3D_HT_header.remove(header); del bpy.types.Scene.director
    for c in reversed(CL): bpy.utils.unregister_class(c)
