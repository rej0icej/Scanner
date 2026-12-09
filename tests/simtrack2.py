exec(open('simfc.py').read().split('u=dict(')[0])
prev=dict(t)
t2=dict(t, done=t["done"]+[(11,7)], s1=2, cur_no=3, cur=[0,0]); tt.settle_sets(t2, prev)
t3=dict(t2, done=t2["done"]+[(11,9)], s1=3, fin=True); tt.settle_sets(t3, t2)
