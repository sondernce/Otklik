"""Pagination, live ownership checks and full-period calendars on disposable data."""
import json
import unittest
from urllib.parse import urlencode

import access
import booking
import run_load
import server
import test_server


class PaginationTest(unittest.TestCase):
    tearDown = test_server.WorkflowTest.tearDown
    request = test_server.WorkflowTest.request

    def setUp(self):
        test_server.WorkflowTest.setUp(self)
        with server.connection() as db:db.execute('DELETE FROM settings')
        tokens,admin,self.future=run_load.seed(server.DB,8,40,80,150)
        self.cookies.update(admin=admin,client=tokens[0],other=tokens[1])
        with server.connection() as db:
            self.cookies['psy']=access.cookie('psychologist',access.issue(db,'psychologist','psy0')).split(';')[0]

    def get(self,who,path,**params):
        return self.request(who,'GET',path+('?' + urlencode(params) if params else ''))

    def pages(self,who,path,key,**params):
        items=[];cursor=params.pop('cursor',None)
        while True:
            code,data=self.get(who,path,**params,**({'cursor':cursor} if cursor else {}))
            self.assertEqual(code,200,data)
            items.extend(data[key]);cursor=data.get('next_cursor')
            if not cursor:return items

    def test_history_is_bounded_and_cursor_has_no_duplicates(self):
        code,first=self.get('client','/api/client/appointments',limit=7)
        self.assertEqual(code,200);self.assertEqual(len(first['appointments']),7)
        self.assertTrue(first['next_cursor'])
        items=self.pages('client','/api/client/appointments','appointments',limit=7)
        self.assertEqual(len(items),40)
        self.assertEqual(len({item['id'] for item in items}),40)
        self.assertEqual(items,sorted(items,key=lambda item:(item['start_at'],item['id']),reverse=True))
        self.assertNotIn('request_key',str(items))

    def test_new_inserts_do_not_move_existing_pages_and_sort_changes_require_refresh(self):
        _,first=self.get('client','/api/client/appointments',limit=5)
        with server.connection() as db:
            db.execute("INSERT INTO slots VALUES('insertedslot','profile0','2000-01-01T00:00:00+00:00','2000-01-01T00:50:00+00:00',0)")
            db.execute("INSERT INTO appointments(id,slot_id,client_id,profile_id,start_at,end_at,price,psychologist_name,status,created_at,request_key) SELECT 'inserted','insertedslot',client_id,profile_id,'2000-01-01T00:00:00+00:00','2000-01-01T00:50:00+00:00',price,psychologist_name,status,created_at,'new-inserted-request' FROM appointments WHERE id='history0'")
        more=self.pages('client','/api/client/appointments','appointments',limit=5,cursor=first['next_cursor'])
        self.assertEqual(len(more),35);self.assertNotIn('inserted',[item['id'] for item in more])
        with server.connection() as db:db.execute("UPDATE appointments SET start_at='1999-01-01T00:00:00+00:00',revision=revision+1 WHERE id='history0'")
        self.assertEqual(self.get('client','/api/client/appointments',limit=5,cursor=first['next_cursor'])[0],409)

    def test_detail_ignores_page_position_but_never_ownership(self):
        code,body=self.get('client','/api/client/appointments',id='history78')
        self.assertEqual(code,200);self.assertEqual([item['id'] for item in body['appointments']],['history78'])
        self.assertEqual(self.get('other','/api/client/appointments',id='history78')[0],404)
        self.assertEqual(self.get('anonymous','/api/client/appointments',id='history78')[0],401)
        self.assertEqual(self.get('psy','/api/psychologist/appointments',id='history1')[0],404)
        _,first=self.get('client','/api/client/appointments',limit=5)
        self.assertEqual(self.get('other','/api/client/appointments',limit=5,cursor=first['next_cursor'])[0],400)

    def test_calendar_returns_whole_period_and_next_meeting_is_not_limited_by_history_page(self):
        start='2000-01-01T00:00:00+00:00'
        from datetime import datetime,timedelta
        now=datetime.fromisoformat(booking.now()).replace(second=0,microsecond=0)
        end=(now+timedelta(days=1)).isoformat()
        self.assertEqual(self.get('client','/api/client/appointments',view='calendar',**{'from':start,'to':end})[0],400)
        first=(now-timedelta(days=10)).isoformat()
        code,body=self.get('client','/api/client/appointments',view='calendar',**{'from':first,'to':end})
        self.assertEqual(code,200,body);self.assertEqual(len(body['appointments']),40)
        self.assertNotIn('history',body['appointments'][0]);self.assertNotIn('psychologist_photo',body['appointments'][0])
        code,created=self.request('client','POST','/api/client/appointments',{'psychologist_id':'profile0','start_at':self.future,'request_key':'nearest-meeting-request'})
        self.assertEqual(code,200,created)
        self.assertEqual(self.get('client','/api/client/appointments',view='next')[1]['appointments'][0]['id'],created['appointment']['id'])

    def test_admin_outcome_filter_applies_before_paging(self):
        with server.connection() as db:
            db.execute("INSERT INTO appointment_outcomes VALUES('history79',NULL,NULL,'held','resolved',1,'admin',?)",(booking.now(),))
        code,body=self.get('admin','/api/admin/appointments',outcome='resolved',limit=1)
        self.assertEqual(code,200,body);self.assertEqual([item['id'] for item in body['appointments']],['history79'])
        self.assertIsNone(body['next_cursor'])
        self.assertEqual(self.get('client','/api/client/appointments',outcome='resolved')[0],400)

    def test_catalog_filters_and_sorts_entire_catalog_before_paging(self):
        for i in range(40):
            with server.connection() as db:
                p=json.loads(db.execute('SELECT data FROM profiles WHERE id=?',(f'profile{i}',)).fetchone()[0])
                p['price']=3000+i;p['style']='structured' if i==39 else 'gentle'
                booking.publish(db,p)
        items=self.pages('anonymous','/api/profiles','profiles',limit=3,style='structured',budget='5000',time='any',topic='anxiety',gender='any')
        self.assertEqual(len(items),40);self.assertEqual(items[0]['id'],'profile0')
        self.assertEqual([item['price'] for item in items],sorted(item['price'] for item in items))
        self.assertEqual(items,self.pages('anonymous','/api/profiles','profiles',limit=3,budget='5000',time='any',topic='anxiety',gender='any'))
        self.assertEqual(self.get('anonymous','/api/profiles',budget=2999)[1]['profiles'],[])
        code,detail=self.get('anonymous','/api/profiles',id='profile39')
        self.assertEqual(code,200);self.assertEqual(len(detail['profiles']),1)
        self.assertNotIn('owner_id',str(detail));self.assertNotIn('contact',str(detail))

    def test_bad_parameters_and_duplicate_parameters_are_rejected(self):
        for route in ('/api/profiles','/api/client/appointments'):
            who='client' if 'client' in route else 'anonymous'
            for params in ({'limit':'0'},{'limit':'101'},{'cursor':'bad'},{'unknown':'value'}):
                self.assertEqual(self.get(who,route,**params)[0],400,(route,params))
            self.assertEqual(self.request(who,'GET',route+'?limit=2&limit=3')[0],400)

    def test_multiple_topics_age_and_times_apply_before_pagination(self):
        from datetime import datetime
        day=datetime.fromisoformat(self.future).strftime('%Y-%m-%d')
        with server.connection() as db:
            for index in range(40):
                p=json.loads(db.execute('SELECT data FROM profiles WHERE id=?',(f'profile{index}',)).fetchone()[0])
                approved=p|{'age':35 if index>=35 else 25,'topics':['anxiety','boundaries','sleep'] if index>=35 else ['anxiety'],'price':3000+index}
                booking.publish(db,approved)
                booking.sync_slots(db,p['id'],[day+'T17:30:00+03:00'])
                p.update(age=60,topics=['loss']);db.execute('UPDATE profiles SET data=? WHERE id=?',(json.dumps(p),p['id']))
        params={'topics':'anxiety,boundaries','age':'30_39','time':'morning,day','limit':2}
        items=self.pages('anonymous','/api/profiles','profiles',**params)
        self.assertEqual([item['id'] for item in items],[f'profile{i}' for i in range(35,40)])
        self.assertTrue(all(item['age']==35 for item in items))
        self.assertEqual(self.get('anonymous','/api/profiles',**(params|{'age':'under30'}))[1]['profiles'],[])
        self.assertEqual(self.get('anonymous','/api/profiles',**(params|{'time':'morning,evening'}))[1]['profiles'],[])
        _,first=self.get('anonymous','/api/profiles',**params)
        self.assertEqual(self.get('anonymous','/api/profiles',**(params|{'age':'any','cursor':first['next_cursor']}))[0],400)

    def test_combined_catalog_filters_reject_ambiguous_values(self):
        for params in ({'topics':'anxiety,no-topic'},{'topics':'unknown,anxiety'},{'topics':''},
                       {'topics':'anxiety','topic':'self'},{'time':'any,day'},{'age':'child'}):
            self.assertEqual(self.get('anonymous','/api/profiles',**params)[0],400,params)

    def test_calendar_includes_reserved_destination_outside_original_period(self):
        from datetime import datetime,timedelta
        source=datetime.fromisoformat(self.future)
        target=(source+timedelta(days=10)).isoformat()
        with server.connection() as db:
            booking.sync_slots(db,'profile0',[self.future,target])
        _,created=self.request('client','POST','/api/client/appointments',{'psychologist_id':'profile0','start_at':self.future,'request_key':'period-source-booking'})
        with server.connection() as db:db.execute("UPDATE booking_settings SET auto_approve=0 WHERE profile_id='profile0'")
        code,proposal=self.request('client','POST','/api/client/appointments/reschedule/propose',{'id':created['appointment']['id'],'revision':0,'start_at':target,'request_key':'period-reschedule-request'})
        self.assertEqual(code,200,proposal)
        bounds={'from':(source+timedelta(days=9)).isoformat(),'to':(source+timedelta(days=11)).isoformat()}
        code,period=self.get('psy','/api/psychologist/appointments',view='calendar',**bounds)
        self.assertEqual(code,200,period)
        self.assertEqual([item['id'] for item in period['appointments']],[created['appointment']['id']])
        self.assertEqual(period['appointments'][0]['change']['start_at'],target)
        schedule=self.get('psy','/api/psychologist/appointments',view='schedule')[1]['appointments']
        self.assertEqual(len(schedule),1);self.assertEqual(schedule[0]['change']['start_at'],target)
        self.assertEqual(self.get('client','/api/client/appointments',view='schedule')[0],400)

    def test_catalog_new_profiles_do_not_enter_existing_snapshot_and_edits_require_refresh(self):
        _,first=self.get('anonymous','/api/profiles',limit=5)
        with server.connection() as db:
            profile=json.loads(db.execute("SELECT data FROM profiles WHERE id='profile0'").fetchone()[0])
            profile.update(id='newprofile',owner_id='newpsy',name='Новый психолог')
            db.execute("INSERT INTO psychologists VALUES('newpsy','new@load.invalid','00','unused')")
            db.execute('INSERT INTO profiles VALUES(?,?)',(profile['id'],json.dumps(profile)))
            booking.publish(db,profile);booking.sync_slots(db,profile['id'],[self.future])
        more=self.pages('anonymous','/api/profiles','profiles',limit=5,cursor=first['next_cursor'])
        self.assertEqual(len(more),35);self.assertNotIn('newprofile',[item['id'] for item in more])
        with server.connection() as db:
            profile=json.loads(db.execute("SELECT data FROM profiles WHERE id='profile0'").fetchone()[0])
            profile['revision']+=1;db.execute("UPDATE profiles SET data=? WHERE id='profile0'",(json.dumps(profile),))
        self.assertEqual(self.get('anonymous','/api/profiles',limit=5,cursor=first['next_cursor'])[0],409)
        self.assertEqual(self.get('anonymous','/api/profiles',limit=5,gender='male',cursor=first['next_cursor'])[0],400)

    def test_catalog_uses_approved_filters_and_half_open_moscow_time_boundaries(self):
        from datetime import datetime,timedelta
        day=(datetime.fromisoformat(self.future)+timedelta(days=1)).strftime('%Y-%m-%d')
        values=[day+'T'+time+':00+03:00' for time in ('05:59','06:00','11:59','12:00','17:30','17:59','18:00','23:59','00:00')]
        # Test one boundary at a time because neighbouring one-minute starts would overlap.
        for index,value in enumerate(values):
            with server.connection() as db:
                profile=json.loads(db.execute("SELECT data FROM profiles WHERE id='profile39'").fetchone()[0])
                approved=profile|{'gender':'male','topics':['burnout'],'price':2500}
                booking.publish(db,approved);booking.sync_slots(db,profile['id'],[value])
                # A private draft cannot change public filtering.
                profile.update(gender='female',topics=['self'],price=500)
                db.execute('UPDATE profiles SET data=? WHERE id=?',(json.dumps(profile),profile['id']))
            for period,expected in [('morning',index in (1,2)),('day',index in (3,4,5)),('evening',index in (6,7)),('morning,evening',index in (1,2,6,7))]:
                code,result=self.get('anonymous','/api/profiles',gender='male',topic='burnout',budget='2500',time=period,limit=1)
                self.assertEqual(code,200,result)
                self.assertEqual(bool(result['profiles']),expected,(value,period))
                if expected:self.assertEqual(result['profiles'][0]['id'],'profile39')

    def test_catalog_excludes_busy_hidden_and_blocked_profiles_before_paging(self):
        with server.connection() as db:
            for ident in ('profile39','profile38'):
                p=json.loads(db.execute('SELECT data FROM profiles WHERE id=?',(ident,)).fetchone()[0]);p['hidden']=True
                db.execute('UPDATE profiles SET data=? WHERE id=?',(json.dumps(p),ident))
            db.execute("INSERT INTO account_states VALUES('psychologist','psy37','blocked',1,?)",(booking.now(),))
        code,created=self.request('client','POST','/api/client/appointments',{'psychologist_id':'profile36','start_at':self.future,'request_key':'catalog-busy-request'})
        self.assertEqual(code,200,created)
        result=self.get('anonymous','/api/profiles',limit=1)[1]
        self.assertEqual(result['profiles'][0]['id'],'profile35')
        for ident in ('profile39','profile38','profile37','profile36'):
            self.assertEqual(self.get('anonymous','/api/profiles',id=ident)[1]['profiles'],[])

    def test_pagination_read_does_not_update_booking_status_or_database_schema(self):
        import catalog,paged_views
        with server.connection() as db:
            before=db.total_changes
            schema=db.execute('PRAGMA user_version').fetchone()[0]
            paged_views.listing(db,'client','client0',{'limit':'1'})
            catalog.listing(db,{'limit':'1'})
            self.assertEqual(db.total_changes,before)
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],schema)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
            self.assertEqual(db.execute('SELECT count(*) FROM appointments').fetchone()[0],80)


if __name__=='__main__':unittest.main()
