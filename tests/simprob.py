import fonbet_scanner as F
T=[1_797_000_000.0]; F.time.time=lambda: T[0]; F.BOARD=False
class TG:
    def send(s,t,route=None,chat=None): print("TG>", t.replace("\n"," | "))
db=F.db_open(); sc=F.Scanner(db,TG())
def m(minute,p1,x,p2,tl,to,tu,s1=0,s2=0):
    return dict(id=7,t1="Арсенал",t2="Челси",league="Англия",minute=minute,s1=s1,s2=s2,c1=4,c2=2,p1=p1,x=x,p2=p2,
                tline=tl,tover=to,tunder=tu,blocked=False,rc="",start=0)
seq=[(55,3.2,2.3,3.4,"1.5",2.0,1.8),(56,3.0,2.3,3.7,"1.5",1.9,1.9),(57,2.6,2.4,4.3,"1.5",1.7,2.1),
     (58,2.3,2.5,5.0,"1.5",1.55,2.4),(59,2.1,2.6,5.8,"1.5",1.45,2.7)]
for s_ in seq:
    for _ in range(6):
        sc.process([m(*s_)]); T[0]+=10
print(F.fb_prob_line(sc.last[7]))
# TT
tt=F.TTScanner(db,TG())
class L: pass
t=dict(id=9,t1="Бойко А",t2="Ильин А",s1=1,s2=0,done=[(11,7)],cur_no=2,cur=(2,6),fin=False,started=True,
       p1=1.6,p2=2.3,sets_odds={2:(2.6,1.5)},p1_open=1.5,p2_open=2.5,league="Лига Про",risky=True)
tt.last[9]=t; t["pr"]=tt.probs(t); tt.swing(t); print("A", F.tt_prob_line(t).replace("\n"," | "))
t2=dict(t,cur=(9,6),sets_odds={2:(1.25,3.8)},p1=1.2,p2=4.2); tt.last[9]=t2; t2["pr"]=tt.probs(t2); tt.swing(t2)
print("B", F.tt_prob_line(t2).replace("\n"," | "))
print(F.bot_answer("тт",sc,tt)); print(F.bot_answer("футбол",sc,tt)); print(F.bot_answer("ильин",sc,tt)); print(F.bot_answer("челси",sc,tt)); print(F.bot_answer("xyz",sc,tt))
class Fd: data_kb=12345
F.LOG.append("12:00 [ГОЛ] test")
print(F.render_board(sc,tt,Fd()).replace("\033[H\033[2J","<CLS>"))
