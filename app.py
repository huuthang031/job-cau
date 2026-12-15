import html
"""Màn hình lọc job tàu từ các tentative.json trên Supabase Storage."""
import os, re, unicodedata, requests, pandas as pd, streamlit as st
from PIL import Image, ImageDraw, ImageFont
import io, base64
import streamlit.components.v1 as components
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / '.env', override=False)
except Exception:
    pass

ALIASES={
 'container':['cntr','container','container_no','container_number','cntr_no','containerid'],
 'yard_pos':['yard_pos','position','pos','location','yard_position'],
 'cy':['transfer_port','designated_pos','cy','cy_code','cy_name','container_yard','yard_code'],
 'transfer_port':['pod','port_of_discharge','discharge_port','transfer_port','transferport'],
 'cargo_type':['cargo_type','cargo','commodity','loai_hang'],
 'size':['size','container_size','iso_size'],
 'status':['yard_status','status','job_status','state'],
 'ptgn':['ptgn','point','destination_type'],
 'weight':['weight','gross_weight','kg','tons','tonnage'],
 'vessel_name':['vessel_name','vessel','ship_name','ship','ten_tau'],
 'truck':['truck','truck_no','vehicle','vehicle_no','transport_vehicle']}
def _get(d, names):
    if not isinstance(d,dict): return ''
    # Chuẩn hóa tên khóa để nhận cả camelCase, PascalCase và khóa có dấu gạch.
    low={re.sub(r'[^a-z0-9]', '', str(k).lower()):v for k,v in d.items()}
    for n in names:
        key=re.sub(r'[^a-z0-9]', '', str(n).lower())
        if key in low and low[key] is not None:return low[key]
    return ''
def _records(obj):
    found=[]
    if isinstance(obj,list):
        for x in obj: found.extend(_records(x))
    elif isinstance(obj,dict):
        # Một dictionary được coi là job khi chứa ít nhất trường định danh container hoặc trạng thái/ vị trí.
        keys={str(k).lower() for k in obj}
        if keys.intersection(set(ALIASES['container'])) or (keys.intersection({'yard_status','status','job_status','state'}) and keys.intersection({'yard_pos','pos','position'})):
            found.append(obj)
        else:
            for v in obj.values(): found.extend(_records(v))
    return found
def _storage_headers():
    # Thông tin đăng nhập Supabase riêng cho nguồn job tàu.
    url=os.getenv('SUPABASE_VESSEL_PLANS_URL','').strip().rstrip('/')
    key=os.getenv('SUPABASE_VESSEL_PLANS_KEY','').strip()
    try:
        secrets=st.secrets
        url=url or str(secrets.get('SUPABASE_VESSEL_PLANS_URL','')).strip().rstrip('/')
        key=key or str(secrets.get('SUPABASE_VESSEL_PLANS_KEY','')).strip()
    except Exception:
        pass
    if not url or not key:
        raise RuntimeError('Thiếu SUPABASE_VESSEL_PLANS_URL hoặc SUPABASE_VESSEL_PLANS_KEY (Supabase riêng cho job tàu).')
    return url,{'apikey':key,'Authorization':'Bearer '+key,'Content-Type':'application/json'}
@st.cache_data(ttl=300, show_spinner='Đang tải dữ liệu...')
def load_jobs():
    from urllib.parse import quote
    url,h=_storage_headers()
    bucket=os.getenv('SUPABASE_VESSEL_PLANS_BUCKET','tos-vessel-plans').strip()
    try:
        bucket=bucket or str(st.secrets.get('SUPABASE_VESSEL_PLANS_BUCKET','tos-vessel-plans')).strip()
    except Exception: pass

    def fetch_json(path):
        enc='/'.join(quote(part, safe='') for part in path.split('/'))
        q=requests.get(f'{url}/storage/v1/object/{bucket}/{enc}',headers=h,timeout=45)
        q.raise_for_status()
        return q.json()

    # Feed tích hợp chỉ là danh sách session/tàu; Jobs thực tế nằm ở
    # <session_id>/jobs.json, còn dữ liệu bổ sung nằm ở tentative.json.
    vessels=[]
    feed_error=''
    try:
        feed=fetch_json('_integration/vessel_ops_feed.json')
        if isinstance(feed,dict) and isinstance(feed.get('vessels'),list):
            vessels=feed['vessels']
    except Exception as e:
        feed_error=str(e)

    if not vessels:
        try:
            rr=requests.get(f'{url}/rest/v1/vessel_sessions',
                headers={**h,'Accept':'application/json'},
                params={'select':'session_id,vessel_name,berth,updated_at','order':'updated_at.desc','limit':'200'},
                timeout=45)
            rr.raise_for_status()
            vessels=rr.json()
        except Exception as e:
            raise RuntimeError('Không lấy được danh sách session từ vessel_ops_feed.vessels hoặc bảng vessel_sessions. '+str(e))

    sessions=[]
    seen=set()
    for v in vessels:
        if not isinstance(v,dict): continue
        sid=str(v.get('session_id') or '').strip()
        if not sid or sid in seen: continue
        seen.add(sid)
        sessions.append({**v,'session_id':sid,'vessel_name':str(v.get('vessel_name') or sid)})

    if not sessions:
        raise RuntimeError('Feed/session không có session_id hợp lệ.')

    def rows_from_doc(doc):
        if isinstance(doc,list): return doc
        if isinstance(doc,dict):
            for key in ('rows','jobs','data','tentative'):
                if isinstance(doc.get(key),list): return doc[key]
            # object record đơn lẻ
            return _records(doc)
        return []

    def normkey(s): return re.sub(r'[^a-z0-9]','',str(s).lower())
    def pick(raw,*names):
        if not isinstance(raw,dict): return ''
        vals={normkey(k):v for k,v in raw.items()}
        for name in names:
            val=vals.get(normkey(name))
            if val is not None: return val
        return ''

    jobs_records=[]; tentative_records=[]
    jobs_total=0; jobs_filtered=0; session_errors=[]
    for v in sessions:
        sid=v['session_id']; vessel=v['vessel_name']; berth=v.get('berth','')
        try:
            job_doc=fetch_json(f'{sid}/jobs.json')
            raw_jobs=rows_from_doc(job_doc)
            for raw in raw_jobs:
                if not isinstance(raw,dict): continue
                jobs_total+=1
                io_value=str(pick(raw,'io','class','job_class','direction')).strip().casefold()
                status_value=str(pick(raw,'status','job_status')).strip().upper()
                # Lọc nguồn: IO Export và mọi trạng thái trừ C.
                cntr=str(pick(raw,'cntr','container','container_no','container_number','cntr_no')).strip().upper()
                if not cntr: continue
                jobs_filtered+=1
                jobs_records.append({
                    'container':cntr,'io':io_value,'vessel_name':vessel,'session_id':sid,'berth':berth,
                    'transfer_port':pick(raw,'pod','port_of_discharge','discharge_port'),
                    'size':pick(raw,'size','container_size'),'cargo_type':pick(raw,'cargo_type','cargo','commodity'),
                    'weight':pick(raw,'weight','gross_weight','tons'),'cy':pick(raw,'cy','designated_pos'),
                    'yard_pos':pick(raw,'yard_pos','yard_position','pos','position','location'),
                    'status':status_value or '—','_jobs_status':status_value or '','tentative_status_raw':'','ptgn':pick(raw,'ptgn','point','destination_type'),
                    'truck':pick(raw,'truck','truck_no','vehicle','vehicle_no'),
                    'opr':pick(raw,'opr','operator'),'pol':pick(raw,'pol'),'fpod':pick(raw,'fpod'),
                    'iso':pick(raw,'iso'),'fe':pick(raw,'fe'),'job_type':pick(raw,'job_type'),
                    'crane':pick(raw,'crane'),'out_plan':pick(raw,'out_plan'),'done_at':pick(raw,'done_at'),
                    '_source':'jobs'})
        except Exception as e:
            session_errors.append(f'{vessel} ({sid}) jobs.json: {e}')

        # Nếu session không có Job đủ điều kiện thì không cần tải Tentative.
        session_jobs=[r for r in jobs_records if r.get('session_id')==sid]
        if not session_jobs:
            continue

        # Tentative lấy theo session, dùng làm nguồn bổ sung theo container.
        try:
            tent_doc=fetch_json(f'{sid}/tentative.json')
            for raw in rows_from_doc(tent_doc):
                if not isinstance(raw,dict): continue
                row={k:_get(raw,aliases) for k,aliases in ALIASES.items()}
                row['vessel_name']=vessel; row['session_id']=sid; row['berth']=berth
                tentative_status_original=str(row.get('status') or '').strip()
                row['tentative_status_raw']=tentative_status_original
                raw_status=tentative_status_original.casefold()
                if raw_status in {'delivery','delivered'}: continue
                if raw_status=='reserved': row['status']='Chưa vào cảng'
                elif raw_status=='stacking': row['status']='Chưa lấy'
                elif raw_status=='outgoing' and str(row.get('ptgn','')).strip().upper()=='TAU-BAI': row['status']='Đang trên xe'
                elif raw_status=='outgoing' and str(row.get('ptgn','')).strip().upper()=='TAU-XE': row['status']='Đã vào cảng'
                else: row['status']=str(row.get('status') or '—')
                row['container']=str(row.get('container') or '').strip().upper()
                row['_source']='tentative'
                if row['container']: tentative_records.append(row)
        except Exception as e:
            msg=f'{vessel} ({sid}) Tentative không tải được: {e}'
            session_errors.append(msg)
            for rec in session_jobs:
                rec['_tentative_error']=msg

    jobs_df=pd.DataFrame(jobs_records)
    if jobs_df.empty:
        # Không có bản ghi phù hợp là kết quả lọc hợp lệ, không phải lỗi tải nguồn.
        return pd.DataFrame(columns=[
            'container','io','vessel_name','session_id','berth','transfer_port','size',
            'cargo_type','weight','cy','yard_pos','status','tentative_status_raw',
            'ptgn','truck','_tentative_error'
        ])

    tent_df=pd.DataFrame(tentative_records)
    if not tent_df.empty:
        tent_df['container']=tent_df['container'].astype(str).str.strip().str.upper()
        tent_df['_merge_key']=tent_df['session_id'].astype(str)+'|'+tent_df['container']
        jobs_df['_merge_key']=jobs_df['session_id'].astype(str)+'|'+jobs_df['container']
        tent_unique=tent_df.drop_duplicates('_merge_key',keep='last').set_index('_merge_key')
        jobs_df=jobs_df.set_index('_merge_key')
        # Ép cột ghép về object/string an toàn trước khi gán. Pandas StringDtype
        # không chấp nhận giá trị số/boolean thô từ Tentative (Invalid value for dtype 'str').
        for col in tent_unique.columns:
            if col not in jobs_df.columns: jobs_df[col]=''
            jobs_df[col]=jobs_df[col].astype('object')
            vals=tent_unique[col].reindex(jobs_df.index).astype('object')
            vals=vals.map(lambda x: str(x).strip() if pd.notna(x) else '')
            if col=='status':
                # Tentative bổ sung trạng thái vận hành, nhưng không được ghi đè Job đã hoàn tất (C).
                completed=jobs_df.get('_jobs_status',jobs_df[col]).astype(str).str.strip().str.upper().eq('C')
                jobs_df[col]=vals.where(vals.astype(str).str.strip().ne(''),jobs_df[col].astype('object'))
                jobs_df.loc[completed,'status']='C'
            else:
                empty=jobs_df[col].isna() | jobs_df[col].astype(str).str.strip().isin(['','nan','None','<NA>'])
                jobs_df.loc[empty,col]=vals.loc[empty]
        jobs_df=jobs_df.reset_index()
    jobs_df['truck']=jobs_df.get('truck','').fillna('').astype(str)
    return jobs_df

def render_export():
    st.subheader('Lọc job tàu')

    # Tải dữ liệu một lần trong phiên; bộ lọc không làm mới nguồn.
    if st.button('🔄 Làm mới dữ liệu', key='reload_vessel_jobs'):
        load_jobs.clear()
        st.session_state.pop('vessel_jobs_df', None)
        st.session_state.pop('vessel_jobs_loaded_result', None)
        st.session_state['vessel_jobs_force_refresh'] = True
        st.rerun()

    try:
        if 'vessel_jobs_df' not in st.session_state:
            st.session_state['vessel_jobs_df'] = load_jobs()
            st.session_state['vessel_jobs_loaded_at'] = pd.Timestamp.now()
        df = st.session_state['vessel_jobs_df'].copy()
    except Exception as e:
        st.error('Không tải/ghép được Jobs với Tentative từ Supabase: '+str(e)); return

    # Cache nguồn hết hạn sau 5 phút; làm mới tự động khi có lần rerun kế tiếp.
    loaded_at=st.session_state.get('vessel_jobs_loaded_at')
    if loaded_at is not None and (pd.Timestamp.now()-loaded_at).total_seconds()>=300:
        try:
            load_jobs.clear()
            df=load_jobs()
            st.session_state['vessel_jobs_df']=df
            st.session_state['vessel_jobs_loaded_at']=pd.Timestamp.now()
        except Exception as e:
            st.warning('Tự làm mới chưa thành công, đang giữ dữ liệu đã tải: '+str(e))

    if df.empty:
        st.info('Hiện tại chưa có Job xuất của tàu nào')
        return
    io_norm=df.get('io',pd.Series('',index=df.index)).astype(str).str.strip().str.casefold()
    status_norm=df.get('status',pd.Series('',index=df.index)).astype(str).str.strip().str.upper()
    df=df[io_norm.isin(['export','exp','e']) & status_norm.ne('C')].copy()
    if df.empty:
        st.info('Hiện tại chưa có Job xuất của tàu nào')
        return

    if '_tentative_error' in df.columns:
        warnings=sorted(set(str(x) for x in df['_tentative_error'].dropna() if str(x).strip()))
        for warning in warnings:
            st.warning(warning + ' — vẫn hiển thị Jobs; cột trạng thái gốc Tentative có thể trống.')

    # Chuẩn hóa kích cỡ thành đúng các nhóm 20, 40 và 45.
    def nhom_size(value):
        m=re.search(r'(?<!\d)(20|40|45)(?!\d)',str(value))
        return m.group(1) if m else ''
    df['size_filter']=df['size'].map(nhom_size)
    vessels=sorted(df.vessel_name.astype(str).replace('',pd.NA).dropna().unique().tolist())
    vessel=st.selectbox('Tàu',vessels,key='vessel_jobs_vessel')
    df_vessel=df[df.vessel_name.astype(str)==vessel].copy()

    def opts(col):
        vals=df_vessel[col].astype(str).replace('',pd.NA).dropna().unique().tolist()
        return ['Tất cả']+sorted(vals)
    cy_vals=['Tất cả']+sorted(x for x in df_vessel['cy'].astype(str).unique() if x.strip())
    if st.session_state.pop('vj_reset_pending',False):
        st.session_state['vj_filter_port']='Tất cả'
        st.session_state['vj_filter_cargo']='General' if 'General' in opts('cargo_type') else 'Tất cả'
        st.session_state['vj_filter_size']='Tất cả'
        st.session_state['vj_filter_cy']='Tất cả'
        st.session_state['vj_filter_low']=None
        st.session_state['vj_filter_high']=None

    with st.form('vessel_jobs_filter_form'):
        c1,c2,c3,c4=st.columns(4)
        with c1: port=st.selectbox('Cảng dỡ',opts('transfer_port'),key='vj_filter_port')
        with c2:
            cargo_options=opts('cargo_type')
            cargo_default=next((i for i,x in enumerate(cargo_options) if str(x).strip().casefold()=='general'),0)
            cargo=st.selectbox('Loại hàng',cargo_options,index=cargo_default,key='vj_filter_cargo')
        with c3:
            size_options=['Tất cả','20','40','45']
            size_options += sorted(x for x in df_vessel['size'].astype(str).str.strip().unique().tolist() if x and x not in size_options)
            size=st.selectbox('Kích cỡ', size_options,key='vj_filter_size')
        with c4: cy=st.selectbox('CY',cy_vals,key='vj_filter_cy')
        w1,w2=st.columns(2)
        with w1: low=st.number_input('Dải tấn – Từ',min_value=0.0,value=None,placeholder='Không giới hạn',step=0.1,key='vj_filter_low')
        with w2: high=st.number_input('Dải tấn – Đến',min_value=0.0,value=None,placeholder='Không giới hạn',step=0.1,key='vj_filter_high')
        b_apply,b_clear=st.columns(2)
        with b_apply: clicked=st.form_submit_button('Áp dụng bộ lọc',type='primary',use_container_width=True)
        with b_clear: clear_clicked=st.form_submit_button('🧹 Xóa bộ lọc',use_container_width=True)

    if clear_clicked:
        st.session_state['vj_reset_pending']=True
        cargo_reset='General' if 'General' in cargo_options else 'Tất cả'
        st.session_state['vessel_jobs_loaded_result']={'vessel':vessel,'port':'Tất cả','cargo':cargo_reset,'size':'Tất cả','cy':'Tất cả','low':None,'high':None}
        st.session_state.pop('vessel_jobs_png',None)
        st.session_state.pop('vessel_jobs_png_name',None)
        st.rerun()

    if clicked:
        st.session_state.pop('vessel_jobs_png', None)
        st.session_state.pop('vessel_jobs_png_name', None)
        st.session_state['vessel_jobs_loaded_result']={'vessel':vessel,'port':port,'cargo':cargo,'size':size,'cy':cy,'low':low,'high':high}

    selected=st.session_state.get('vessel_jobs_loaded_result')
    if not selected or selected.get('vessel')!=vessel:
        selected={'vessel':vessel,'port':'Tất cả','cargo':'Tất cả','size':'Tất cả','cy':'Tất cả','low':None,'high':None}
        st.session_state['vessel_jobs_loaded_result']=selected

    f=df_vessel.copy()

    # Chuẩn hóa giá trị lọc để tránh lệch do khoảng trắng, chữ hoa/thường hoặc ô rỗng.
    def gia_tri_loc(value):
        value=str(value if value is not None else '').strip()
        return value.casefold()

    for col,key in [('transfer_port','port'),('cargo_type','cargo'),('cy','cy')]:
        val=str(selected.get(key,'Tất cả') or 'Tất cả').strip()
        if val.casefold()!='tất cả':
            f=f[f[col].map(gia_tri_loc)==gia_tri_loc(val)]

    # Lọc theo nhóm 20/40/45 hoặc khớp chính xác mã size như 40HC, 40DC.
    size_value=str(selected.get('size','Tất cả') or 'Tất cả').strip().upper()
    if size_value.casefold()!='tất cả':
        if size_value in {'20','40','45'}:
            f=f[f['size_filter'].astype(str).str.strip()==size_value]
        else:
            f=f[f['size'].astype(str).str.strip().str.upper()==size_value]
    f['_weight_num']=pd.to_numeric(f.weight.astype(str).str.replace(',','.',regex=False).str.extract(r'(-?\d+(?:\.\d+)?)')[0],errors='coerce')
    if selected.get('low') is not None: f=f[f._weight_num>=selected['low']]
    if selected.get('high') is not None: f=f[f._weight_num<=selected['high']]

    # Khi bật checkbox, ẩn các container có trạng thái Đang trên xe hoặc Đã vào cảng.
    if st.session_state.get('vj_hide_outgoing',False):
        status_norm=f['status'].astype(str).str.strip().str.casefold()
        f=f[~status_norm.isin({'đang trên xe','đã vào cảng'})]

    # Chuẩn hóa Unicode để nhận diện trạng thái tiếng Việt có dấu chính xác.
    def sort_norm(value):
        txt=str(value if value is not None else '').strip().casefold().replace('đ','d')
        txt=''.join(ch for ch in unicodedata.normalize('NFD',txt) if unicodedata.category(ch)!='Mn')
        return re.sub(r'\s+',' ',txt)

    def has_yard_position(value):
        txt=sort_norm(value)
        return txt not in {'','nan','none','null','-','--','---','—','–','n/a','na'}

    def completed_status(value):
        txt=sort_norm(value)
        # Chỉ nhận diện trạng thái đã hoàn tất; không dùng từ 'lấy' đơn lẻ
        # vì 'Chưa lấy' là trạng thái chưa hoàn thành.
        return any(token in txt for token in (
            'da vao cang','da lay','lay hang','lay cont','lay xuong',
            'da giao','da xuong','da ha','da xuat','da hoan tat',
            'hoan thanh','completed','complete','delivered','picked',
            'done','finished'
        ))

    f['_sort_done']=f['status'].map(completed_status).astype(int)
    f['_sort_haspos']=f['yard_pos'].map(has_yard_position).astype(int)
    f['_sort_pos']=f['yard_pos'].map(sort_norm)
    f['_sort_cy']=f['cy'].map(sort_norm)
    # 0: chưa hoàn tất có vị trí; 1: chưa hoàn tất không vị trí; 2: hoàn tất.
    f['_sort_group']=0
    f.loc[(f['_sort_done']==0)&(f['_sort_haspos']==0),'_sort_group']=1
    f.loc[f['_sort_done']==1,'_sort_group']=2
    # Nhóm có vị trí sắp theo vị trí; nhóm không vị trí sắp theo CY.
    f['_sort_primary']=f['_sort_pos']
    f.loc[f['_sort_haspos']==0,'_sort_primary']=f.loc[f['_sort_haspos']==0,'_sort_cy']
    f=f.sort_values(
        by=['_sort_group','_sort_primary','_sort_cy','container'],
        ascending=[True,True,True,True],kind='mergesort',na_position='last'
    )
    f=f.drop(columns=['_sort_done','_sort_haspos','_sort_pos','_sort_cy','_sort_group','_sort_primary'])
    f.insert(0,'STT',range(1,len(f)+1))
    f=f.rename(columns={'container':'Số container','yard_pos':'Vị trí','cy':'CY','transfer_port':'Cảng dỡ','weight':'TL','cargo_type':'Loại hàng','size':'Kích cỡ','status':'Trạng thái'})
    f=f.rename(columns={'truck':'Xe vận chuyển','tentative_status_raw':'Trạng thái gốc (Tentative)'})
    cols=['STT','Số container','Kích cỡ','Vị trí','CY','Cảng dỡ','TL','Loại hàng','Trạng thái','Trạng thái gốc (Tentative)','Xe vận chuyển']
    view=f[[c for c in cols if c in f.columns]].copy()
    # Hiển thị trọng lượng với đúng hai chữ số thập phân.
    if 'TL' in view.columns:
        def dinh_dang_tl(value):
            try:
                num=pd.to_numeric(str(value).replace(',', '.'),errors='coerce')
                return f'{num:.2f}' if pd.notna(num) else str(value)
            except Exception:
                return str(value)
        view['TL']=view['TL'].map(dinh_dang_tl)
    st.caption(f'{len(f):,} job phù hợp thuộc tàu {vessel}')

    def tao_anh_bang(data, title):
        # Dùng font Unicode đóng gói cùng ứng dụng để không phụ thuộc font của máy chủ.
        font_path=os.path.join(os.path.dirname(__file__), 'DejaVuSans.ttf')
        font=ImageFont.truetype(font_path,13)
        bold=ImageFont.truetype(font_path,13)
        pad=7; row_h=24; title_h=34
        probe=ImageDraw.Draw(Image.new('RGB',(1,1),'white'))
        widths=[]
        for col in data.columns:
            w=probe.textbbox((0,0),str(col),font=bold)[2]
            for val in data[col].astype(str):
                w=max(w,probe.textbbox((0,0),val,font=font)[2])
            # Chiều rộng sát nội dung, không ép cột tối thiểu quá lớn.
            widths.append(min(max(w+2*pad,42),260))
        img=Image.new('RGB',(sum(widths),title_h+(len(data)+1)*row_h+6),'white')
        draw=ImageDraw.Draw(img)
        draw.text((pad,7),title,font=bold,fill='#17324d')
        y=title_h
        for j,col in enumerate(data.columns):
            x=sum(widths[:j])
            draw.rectangle((x,y,x+widths[j]-1,y+row_h-1),fill='#e8eef5',outline='#9aa9b8')
            draw.text((x+pad,y+4),str(col),font=bold,fill='#17324d')
        y+=row_h
        for i,(_,row) in enumerate(data.iterrows()):
            x=0
            status=str(row.get('Trạng thái',''))
            bg='#e2f4df' if 'Đang trên xe' in status else ('#dceeff' if 'Đã vào cảng' in status else ('#ffffff' if i%2==0 else '#f6f8fa'))
            for j,col in enumerate(data.columns):
                draw.rectangle((x,y,x+widths[j]-1,y+row_h-1),fill=bg,outline='#c7cdd3')
                val=str(row[col])
                # Giữ nguyên nội dung; cột được đo theo nội dung để hạn chế cắt chữ.
                draw.text((x+pad,y+4),val,font=font,fill='#222222')
                x+=widths[j]
            y+=row_h
        buf=io.BytesIO(); img.save(buf,format='PNG'); return buf.getvalue()

    # Checkbox đặt cạnh nút chụp; mặc định bỏ chọn, khi bật loại mọi job có status Outgoing.
    c_capture,c_hide=st.columns([1,1.35],vertical_alignment='center')
    with c_capture:
        capture_clicked=st.button('📸 Chụp ảnh bảng',key='vessel_jobs_capture')
    with c_hide:
        st.checkbox('Ẩn cont Đang trên xe / Đã vào cảng',value=False,key='vj_hide_outgoing',
                    help='Khi bật, loại các container có trạng thái Đang trên xe hoặc Đã vào cảng khỏi bảng và ảnh chụp.')
    if capture_clicked:
        try:
            st.session_state['vessel_jobs_png']=tao_anh_bang(view,f'Lọc job tàu — {vessel}')
            st.session_state['vessel_jobs_png_name']=f'Loc_job_{vessel}.png'
        except Exception as e:
            st.error(f'Không tạo được ảnh bảng: {e}')
    if st.session_state.get('vessel_jobs_png'):
        # Hiển thị PNG ngay trong trang để người dùng nhấn giữ ảnh và lưu vào Photos.
        st.info('Trên iPhone: nhấn giữ trực tiếp ảnh bên dưới → Lưu vào Ảnh. Không mở tab mới.')
        st.image(st.session_state['vessel_jobs_png'], caption='Ảnh toàn bộ bảng đã lọc', use_container_width=True)

    # Sắp xếp thứ tự cột ngay trên DataFrame trước khi áp dụng style và hiển thị.
    def mau_dong(row):
        trang_thai=str(row.get('Trạng thái',''))
        if 'Đang trên xe' in trang_thai:
            return ['background-color: #e2f4df; color: #183b1b']*len(row)
        if 'Đã vào cảng' in trang_thai:
            return ['background-color: #dceeff; color: #173b62']*len(row)
        return ['']*len(row)
    # Dùng bảng HTML cuộn ngang trên mobile để không bị Streamlit cắt cột.
    # Kích thước chữ và padding thu gọn; nội dung ô được giữ nguyên, không ellipsis.
    import html
    html_rows=[]
    for _, row in view.iterrows():
        status=str(row.get('Trạng thái',''))
        if 'Đang trên xe' in status:
            bg='#e2f4df'
        elif 'Đã vào cảng' in status:
            bg='#dceeff'
        else:
            bg='#ffffff'
        cells=[]
        for col in view.columns:
            val='' if pd.isna(row[col]) else str(row[col])
            cells.append(f'<td>{html.escape(val)}</td>')
        html_rows.append(f'<tr style="background:{bg}">' + ''.join(cells) + '</tr>')
    headers=''.join(f'<th>{html.escape(str(c))}</th>' for c in view.columns)
    table_html=f'''
    <div style="width:100%;max-width:100%;overflow-x:auto;-webkit-overflow-scrolling:touch;border:1px solid #888;border-radius:5px">
      <table style="border-collapse:collapse;table-layout:auto;width:max-content;min-width:100%;font-size:10px;line-height:1.15;color:#222;background:#fff">
        <thead><tr>{headers}</tr></thead>
        <tbody>{''.join(html_rows)}</tbody>
      </table>
    </div>
    <style>
      div:has(> table) th, div:has(> table) td {{border:1px solid #b8c0c8;padding:2px 4px;text-align:left;white-space:nowrap;}}
      div:has(> table) th {{background:#e8eef5;color:#17324d;font-weight:600;white-space:normal;overflow-wrap:anywhere;}}
      div:has(> table) td:nth-child(1), div:has(> table) th:nth-child(1) {{text-align:center;padding-left:2px;padding-right:2px}}
      div:has(> table) td:nth-child(2), div:has(> table) th:nth-child(2) {{min-width:94px}}
      div:has(> table) td:nth-child(3), div:has(> table) th:nth-child(3) {{min-width:42px}}
      div:has(> table) td:nth-child(4), div:has(> table) th:nth-child(4) {{min-width:78px}}
      div:has(> table) td:nth-child(5), div:has(> table) th:nth-child(5) {{min-width:28px}}
      div:has(> table) td:nth-child(6), div:has(> table) th:nth-child(6) {{min-width:45px}}
      div:has(> table) td:nth-child(7), div:has(> table) th:nth-child(7) {{min-width:34px}}
      div:has(> table) td:nth-child(8), div:has(> table) th:nth-child(8) {{min-width:48px}}
      div:has(> table) td:nth-child(9), div:has(> table) th:nth-child(9) {{min-width:58px}}
    </style>'''
    st.markdown(table_html,unsafe_allow_html=True)


@st.fragment(run_every='60s')
def render_productivity():
    st.subheader('📊 Sản lượng xe')
    if st.button('🔄 Làm mới dữ liệu', key='refresh_productivity_data'):
        st.session_state.pop('vessel_jobs_df', None)
        st.session_state.pop('vessel_jobs_loaded_at', None)
        load_jobs.clear()
        st.rerun()
    st.caption('Tự làm mới dữ liệu mỗi 60 giây khi trang đang mở.')
    try:
        from zoneinfo import ZoneInfo
        refresh_now=pd.Timestamp.now(tz=ZoneInfo('Asia/Ho_Chi_Minh'))
        loaded_at=st.session_state.get('vessel_jobs_loaded_at')
        age_seconds=(refresh_now-loaded_at).total_seconds() if loaded_at is not None else 999999
        if 'vessel_jobs_df' not in st.session_state or age_seconds >= 60:
            # Tự tải lại nguồn Jobs tối đa mỗi 60 giây khi tab đang mở.
            load_jobs.clear()
            st.session_state['vessel_jobs_df']=load_jobs()
            st.session_state['vessel_jobs_loaded_at']=refresh_now
        raw=st.session_state['vessel_jobs_df'].copy()
    except Exception as e:
        st.error('Không tải được dữ liệu sản lượng: '+str(e)); return
    if raw.empty:
        st.info('Hiện tại chưa có Job nhập hoàn thành.')
        return
    io_norm=raw.get('io',pd.Series('',index=raw.index)).astype(str).str.strip().str.casefold()
    status_norm=raw.get('status',pd.Series('',index=raw.index)).astype(str).str.strip().str.upper()
    # Nguồn xác định rõ: Import, Completed (C), thời điểm done_at.
    d=raw[io_norm.isin(['import','imp','i']) & status_norm.eq('C')].copy()
    if d.empty:
        st.info('Hiện tại chưa có Job nhập hoàn thành.')
        return
    # Streamlit Cloud thường chạy UTC. Chuyển done_at và now về múi giờ VN,
    # xử lý cả ISO có Z/offset lẫn chuỗi timestamp không có timezone.
    from zoneinfo import ZoneInfo
    vn_tz=ZoneInfo('Asia/Ho_Chi_Minh')
    done_raw=d.get('done_at',pd.Series(None,index=d.index)).astype(str).str.strip()
    parsed=pd.to_datetime(done_raw,errors='coerce',utc=True)
    # Với timestamp naive (không Z/offset), giả định nguồn TOS đã ghi giờ VN.
    naive_mask=done_raw.ne('') & ~done_raw.str.contains(r'(Z|[+-]\\d{2}:?\\d{2})$',case=False,regex=True)
    naive_local=pd.to_datetime(done_raw.where(naive_mask),errors='coerce')
    if naive_local.notna().any():
        naive_local=naive_local.dt.tz_localize(vn_tz,ambiguous='NaT', nonexistent='NaT').dt.tz_convert('UTC')
        parsed.loc[naive_mask]=naive_local.loc[naive_mask]
    d['_done']=parsed.dt.tz_convert(vn_tz)
    d=d[d['_done'].notna()].copy()
    if d.empty:
        st.warning('Có Job Import trạng thái C nhưng chưa có done_at hợp lệ.')
        return
    now=pd.Timestamp.now(tz=vn_tz)
    hour=now.hour
    shift_start=(hour//6)*6
    start=now.normalize()+pd.Timedelta(hours=shift_start)
    end=start+pd.Timedelta(hours=6)
    d=d[(d['_done']>=start)&(d['_done']<=now)].copy()
    st.caption(f"Thời gian thống kê: {start.strftime('%d/%m/%Y %H:%M')} – {now.strftime('%d/%m/%Y %H:%M')}  |  Ca: {start.strftime('%H:%M')}–{end.strftime('%H:%M')}")
    if d.empty:
        st.info('Hiện tại chưa có Job nhập hoàn thành trong khoảng thời gian thống kê.')
        return

    # Dedupe container trong phạm vi tàu/session để không cộng trùng sản lượng.
    d['container']=d.get('container',pd.Series('',index=d.index)).astype(str).str.strip().str.upper()
    d=d.sort_values('_done').drop_duplicates(['session_id','container'],keep='last')
    size_raw=d.get('size',pd.Series('',index=d.index)).astype(str).str.strip()
    size= size_raw.str.extract(r'(?<!\\d)(20|40)(?!\\d)',expand=False)
    d['_20']=size.eq('20').astype(int)
    d['_40']=size.eq('40').astype(int)
    d['truck']=d.get('truck',pd.Series('',index=d.index)).fillna('').astype(str).str.strip()
    d['vessel_name']=d.get('vessel_name',pd.Series('Chưa rõ tàu',index=d.index)).fillna('Chưa rõ tàu').astype(str).str.strip()
    d.loc[d['vessel_name'].eq(''),'vessel_name']='Chưa rõ tàu'

    for vessel, group in d.groupby('vessel_name',sort=False):
        st.markdown(f'### 🚢 {vessel}')
        # Tổng hợp sản lượng theo từng xe trong tàu/ca.
        group=group.copy()
        group['truck']=group['truck'].replace({'nan':'','None':'','<NA>':''}).astype(str).str.strip()
        by_truck=group[group['truck'].ne('')].copy()
        if by_truck.empty:
            st.info('Không có thông tin truck cho các Job hoàn thành trong ca.')
            continue
        rows=[]
        for truck, tg in by_truck.groupby('truck',sort=False):
            last_done=tg['_done'].max()
            c20=int(tg['_20'].sum())
            c40=int(tg['_40'].sum())
            rows.append({
                'Số xe':truck,
                'Cont 20':c20,
                'Cont 40':c40,
                'Tổng':c20+c40,
                'Thời gian cuối cùng':last_done.strftime('%d/%m/%Y %H:%M')
            })
        truck_table=pd.DataFrame(rows).sort_values('Số xe',key=lambda s:s.str.casefold()).reset_index(drop=True)
        truck_table.insert(0,'STT',range(1,len(truck_table)+1))
        # Responsive HTML trong iframe Streamlit để table co theo viewport.
        headers=list(truck_table.columns)
        html_rows=[]
        for _, rr in truck_table.iterrows():
            cells=[]
            for col in headers:
                val=rr[col]
                if col in ('Cont 20','Cont 40','Tổng') and (pd.isna(val) or val == 0):
                    val=''
                elif pd.isna(val):
                    val=''
                else:
                    val=str(val)
                cells.append('<td>'+html.escape(val)+'</td>')
            html_rows.append('<tr>'+''.join(cells)+'</tr>')
        html_doc='''<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">
<style>
*{box-sizing:border-box}body{margin:0;font-family:Arial,sans-serif;color:#222}
table{width:100%;border-collapse:collapse;table-layout:fixed;font-size:13px}
th,td{border:1px solid #d9dee5;padding:7px 4px;text-align:center;overflow-wrap:anywhere}
th{background:#f1f5f9;font-weight:600}
th:nth-child(1),td:nth-child(1){width:6%}th:nth-child(2),td:nth-child(2){width:14%}
th:nth-child(3),td:nth-child(3),th:nth-child(4),td:nth-child(4),th:nth-child(5),td:nth-child(5){width:10%}
th:nth-child(6),td:nth-child(6){width:50%}
@media(max-width:600px){table{font-size:10px}th,td{padding:5px 1px;word-break:break-word}
th:nth-child(1),td:nth-child(1){width:7%}th:nth-child(2),td:nth-child(2){width:15%}
th:nth-child(3),td:nth-child(3),th:nth-child(4),td:nth-child(4),th:nth-child(5),td:nth-child(5){width:10%}
th:nth-child(6),td:nth-child(6){width:48%;font-size:9px}}
</style></head><body><table><thead><tr>'''
        html_doc+=''.join('<th>'+html.escape(str(h))+'</th>' for h in headers)
        html_doc+='</tr></thead><tbody>'+''.join(html_rows)+'</tbody></table></body></html>'
        st.components.v1.html(html_doc,height=min(42*(len(truck_table)+1)+10,400),scrolling=False)


def render():
    tab1,tab2=st.tabs(['🚢 Lọc Job Cầu','📊 Sản lượng xe'])
    with tab1:
        render_export()
    with tab2:
        render_productivity()


st.set_page_config(page_title='Lọc Job Tàu', page_icon='🚢', layout='wide')
st.markdown('''
<style>
@media (min-width: 900px) {
  .stMainBlockContainer {
    max-width: 1280px !important;
    margin-left: auto !important;
    margin-right: auto !important;
    padding-left: 2rem !important;
    padding-right: 2rem !important;
  }
}
@media (max-width: 899px) {
  .stMainBlockContainer {
    max-width: 100% !important;
    padding-left: 1rem !important;
    padding-right: 1rem !important;
  }
}
</style>
''', unsafe_allow_html=True)
st.title('🚢 Lọc Job Tàu')
render()
