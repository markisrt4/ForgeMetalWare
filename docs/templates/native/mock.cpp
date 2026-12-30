#include <gmock/gmock.h>

TEST(Callback, ReceivesValue) {
  testing::MockFunction<void(int)> callback;
  EXPECT_CALL(callback, Call(7));
  callback.Call(7);
}
