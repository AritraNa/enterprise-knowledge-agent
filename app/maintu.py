# Response A (Flawed)
def merge(intervals):
    if not intervals:
        return []
    merged = []
    for i in range(len(intervals)):
        print(not merged)
        if not merged or merged[-1][1] < intervals[i][0]:
            merged.append(intervals[i])
            print(merged[-1], merged[-1][1], intervals[i][0])
        else:
            print(merged[-1][1], intervals[i][1], max(merged[-1][1], intervals[i][1]))

            merged[-1][1] = max(merged[-1][1], intervals[i][1])
    return merged


# Response B (Correct & Idiomatic)
def merge_two(intervals):
    intervals.sort(key=lambda x: x[0])
    # Sort by start time of each interval
    merged = []
    for interval in intervals:
        if not merged or merged[-1][1] < interval[0]:
            merged.append(interval)
        else:
            merged[-1][1] = max(merged[-1][1], interval[1])
    return merged


# function merge(interval){

#     const sortedInterval=interval.sort((a,b)=>a[0]<b[0])
#     let merged = []
#     for (const interv of sortedInterval){
#         if (merged.length === 0 || merged[-1][1] < interv[0] ){
#             merged.push(interval)
#         }
#         else{
#             merged[-1][1] = Math.max(merged[-1][1], interval[1])
#         }
#     }
# }
print(merge_two([[2, 3], [1, 2], [4, 5]]))
