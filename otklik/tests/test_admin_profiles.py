import json
import unittest
import test_pagination
import server

class AdminProfilesTest(unittest.TestCase):
    setUp=test_pagination.PaginationTest.setUp
    tearDown=test_pagination.PaginationTest.tearDown
    request=test_pagination.PaginationTest.request
    get=test_pagination.PaginationTest.get
    pages=test_pagination.PaginationTest.pages

    def test_search_pages_status_and_id(self):
        path='/api/admin/profiles'
        code,first=self.get('admin',path,limit=7)
        self.assertEqual(code,200);self.assertEqual(len(first['profiles']),7)
        items=self.pages('admin',path,'profiles',limit=7)
        self.assertEqual(len(items),40);self.assertEqual(len({p['id'] for p in items}),40)
        with server.connection() as db:
            p=json.loads(db.execute("SELECT data FROM profiles WHERE id='profile0'").fetchone()[0])
            p.update(name='Екатерина Проверка',status='rejected',hidden=True,revision=99)
            db.execute('UPDATE profiles SET data=? WHERE id=?',(json.dumps(p),'profile0'))
            email=db.execute("SELECT email FROM psychologists WHERE id='psy0'").fetchone()[0]
        for query in ('ЕКАТЕРИНА',email.upper()):
            code,result=self.get('admin',path,q=query)
            self.assertEqual(code,200);self.assertEqual([p['id'] for p in result['profiles']],['profile0'])
        for status in ('hidden','rejected'):
            self.assertIn('profile0',[p['id'] for p in self.get('admin',path,status=status)[1]['profiles']])
        self.assertEqual(self.get('admin',path,id='profile0')[1]['profiles'][0]['name'],'Екатерина Проверка')
        self.assertEqual(self.get('admin',path,limit=7,cursor=first['next_cursor'])[0],409)
        self.assertEqual(self.get('admin',path,q='nobody here')[1]['profiles'],[])

    def test_roles_and_cursor_scope(self):
        path='/api/admin/profiles'
        for who in ('client','psy','other'):
            self.assertEqual(self.get(who,path)[0],401)
        _,first=self.get('admin',path,limit=5)
        for params in ({'limit':0},{'status':'invalid'},{'q':'x'*201},{'limit':5,'q':'new','cursor':first['next_cursor']}):
            self.assertEqual(self.get('admin',path,**params)[0],400)
        with server.connection() as db:
            p=json.loads(db.execute("SELECT data FROM profiles WHERE id='profile0'").fetchone()[0]);p['deleted']=True
            db.execute('UPDATE profiles SET data=? WHERE id=?',(json.dumps(p),'profile0'))
        self.assertEqual([p['id'] for p in self.get('admin',path,status='deleted')[1]['profiles']],['profile0'])

    def test_new_insert_and_literal_search(self):
        path='/api/admin/profiles'
        _,first=self.get('admin',path,limit=7)
        with server.connection() as db:
            p=json.loads(db.execute("SELECT data FROM profiles WHERE id='profile0'").fetchone()[0])
            p.update(id='insertedprofile',name='Имя % и _')
            db.execute('INSERT INTO profiles VALUES(?,?)',(p['id'],json.dumps(p)))
        rest=self.pages('admin',path,'profiles',limit=7,cursor=first['next_cursor'])
        self.assertEqual(len(rest),33);self.assertNotIn('insertedprofile',[p['id'] for p in rest])
        self.assertEqual([p['id'] for p in self.get('admin',path,q='%')[1]['profiles']],['insertedprofile'])
