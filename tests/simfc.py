import fonbet_scanner as F
F.BOARD=False
T=[1_798_000_000.0]; F.time.time=lambda: T[0]
class TG:
    def send(s,t,route=None,chat=None): print("TG>", t); print("-----")
db=F.db_open(); sc=F.Scanner(db,TG())
base=dict(id=3,t1="Арсенал",t2="Челси",league="Англия",s1=0,s2=0,c1=0,c2=0,p1=2.1,x=3.4,p2=3.5,tline="2.5",tover=1.9,tunder=1.9,blocked=False,rc="")
sc.pre([dict(base,minute=0,start=T[0]+600)])
for minute,s1 in [(14,0),(15,0),(16,0),(30,1),(45,1),(45,1),(45,1),(45,1)]:
    m=dict(base,minute=minute,s1=s1,tline="2.5" if s1==0 else "2.5",start=0)
    sc.process([m]); T[0]+=60
tt=F.TTScanner(db,TG())
t=dict(id=5,t1="Бойко А",t2="Ильин А",s1=1,s2=0,done=[(11,8)],cur_no=2,cur=(0,0),fin=False,started=True,
       p1=1.6,p2=2.3,sets_odds={2:(1.5,2.5),3:(1.7,2.1)},p1_open=1.7,p2_open=2.1,league="Лига Про",risky=True,tline="74.5",tover=1.85,tunder=1.9)
t["pr"]=tt.probs(t); tt.set_forecast(t)
u=dict(t,id=6,started=False,done=[],cur_no=1,s1=0,s2=0,start=T[0]+300); tt.pre(u)
