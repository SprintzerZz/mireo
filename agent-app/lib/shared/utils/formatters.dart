String formatDateTimeShort(DateTime dt) {
  final local = dt.toLocal();
  final m = local.month.toString().padLeft(2, '0');
  final d = local.day.toString().padLeft(2, '0');
  final h = local.hour.toString().padLeft(2, '0');
  final min = local.minute.toString().padLeft(2, '0');
  return '$m-$d $h:$min';
}

String agentDisplayName(String? agentId) {
  switch (agentId) {
    case 'secretary_agent':
      return '秘书助手';
    case 'legal_agent':
      return '法律助手';
    case 'device_hand_agent':
      return '手机长手';
    case 'memory_command':
      return '记忆管家';
    case 'supervisor':
      return '私人总管';
    default:
      return agentId ?? '私人总管';
  }
}

String categoryDisplayName(String category) {
  switch (category) {
    case 'train_12306':
      return '12306 出行';
    case 'weather':
      return '天气预警';
    case 'viewing':
      return '看房预约';
    case 'rental_legal':
      return '租房法律';
    case 'rental_pay':
      return '交租提醒';
    case 'rental_expire':
      return '到期续租';
    default:
      return category;
  }
}
