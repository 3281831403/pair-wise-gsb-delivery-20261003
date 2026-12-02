import tomlkit
arr = tomlkit.parse("x=[10, 20, 30, 40]\n")["x"]
arr.reorder([3, 0])
print("list:", list(arr), "len:", len(arr), "index_map:", arr._index_map)
# post-reorder list ops still work
arr.append(99)
arr[0] = 7
del arr[1]
arr.insert(0, 5)
print("after ops:", arr.as_string())
print("reparse:", list(tomlkit.parse("x=" + arr.as_string())["x"]))
print("map ok:", all(arr._index_map[k] == pos for k, pos in arr._index_map.items()))
